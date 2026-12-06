"""Source-owned repair of transport-saturated worksheet fields.

Verbatim source bytes can be restored only unambiguously. Unfinished model
prose is never continued with more unconstrained prose: it is reauthored as
one bounded typed assertion and published only through the original atomic
row/checkpoint boundary. The host cannot prove semantic entailment by text
length, punctuation, or the presence of JSON alone.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from copy import deepcopy
from typing import Any

from jsonschema import Draft202012Validator

from .worksheet_atomic_chunker import worksheet_chunk_schema

# This only handles unconstrained prose strings. Enumerated source hooks,
# state DSL, exact IDs, Java ABI selectors and original user literals never
# pass this predicate. Both lengths come from the existing schema contracts.
_SENTENCE_ENDINGS = ".!?。！？"
_END_MARKERS = (*_SENTENCE_ENDINGS, ";")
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
    # A completed canonical row can be wider than the narrow page used for
    # another transport. Compare against the limit that can apply to this value.
    limit = cap if len(value) <= cap < maximum else maximum
    return not _is_closed_reauthored_prose(value, limit)


def _balanced_prose_delimiters(text: str) -> bool:
    pairs = {")": "(", "]": "[", "}": "{"}
    opened = []
    for character in text:
        if character in "([{":
            opened.append(character)
        elif character in pairs and (not opened or opened.pop() != pairs[character]):
            return False
    return not opened


def _is_closed_reauthored_prose(value: str, maximum: int | None) -> bool:
    """Check lexical closure within a field's capacity, independently of provenance."""
    if not isinstance(value, str) or not value or value != value.strip():
        return False
    if (maximum is not None and len(value) > maximum) or value.endswith(("...", "…")):
        return False
    text = value.rstrip(_SENTENCE_ENDINGS).rstrip()
    if not text or text.endswith((",", ":", ";", "-", "/", "(", "[", "{", "\\")):
        return False
    # Near a decoder boundary, require an explicit sentence end and reject
    # its common false positives. Length alone cannot make a closed draft
    # incomplete or certify an unterminated one.
    if maximum is not None and len(value) >= maximum - 4 and (
        value[-1] not in _SENTENCE_ENDINGS
        or not _balanced_prose_delimiters(text)
        or re.search(r"(\S)\1{23,}", text)
    ):
        return False
    last = text.rsplit(None, 1)[-1].casefold()
    return last not in {
        "and", "or", "not", "because", "while", "when", "if",
        "is", "are", "was", "were", "a", "an", "the", "to", "of", "by",
        "equals", "equal", "becomes", "contains", "includes", "then",
        "with", "from", "into", "using", "as", "at", "for", "in",
    }



def ui_action_intent_needs_repair(record, *, transport_cap=None):
    """Inspect the active string, even when the enclosing schema is a union."""
    from .source_ui_actions import ACTION_INTENT_MAX_CHARS, ACTION_LABEL_MAX_CHARS
    action = record.get("server_action")
    intent = action.get("intent") if isinstance(action, Mapping) else action
    if not isinstance(intent, str):
        return False
    if not intent.strip():
        return True
    # A legacy metadata record used intent as its 160-character display
    # label. A fresh label-bearing record has the separate semantic bound.
    cap = transport_cap
    if cap is None:
        cap = (ACTION_INTENT_MAX_CHARS if isinstance(action, Mapping) and
               "label" in action else ACTION_LABEL_MAX_CHARS)
    return _needs_completion(intent, {"type": "string", "maxLength": cap},
        {"type": "string", "maxLength": ACTION_INTENT_MAX_CHARS})


def repair_ui_action_intent(router, record, *, original_source, budget=None,
                            transport_cap=None):
    """Reauthor a clipped semantic description, never append guessed text.

    Preserve approved inputs and display metadata outside this function.
    The previous draft is diagnostic only, not original user evidence.
    """
    from .source_ui_actions import ACTION_INTENT_MAX_CHARS
    from .fixed_template_generation import _validate_native_arguments
    from .authored_structured_design import _is_model_protocol_contamination
    from .planning_timing_provenance import invented_numeric_timing_fields
    import json

    action = record.get("server_action")
    prior = action.get("intent") if isinstance(action, Mapping) else action
    if not ui_action_intent_needs_repair(record, transport_cap=transport_cap):
        return prior
    if not isinstance(original_source, str) or not original_source.strip():
        raise ValueError("UI_ACTION_INTENT_ORIGINAL_SOURCE_REQUIRED")
    # Exact continuation is allowed only when the entire prefix plus suffix
    # is an original contiguous source span. Paraphrases need a fresh plan.
    if isinstance(prior, str) and prior and prior in original_source:
        try:
            joined = prior + _exact_original_continuation(
                original_source, prior, ACTION_INTENT_MAX_CHARS)
        except ValueError:
            joined = None
        if joined and _is_closed_reauthored_prose(joined, ACTION_INTENT_MAX_CHARS):
            return joined
    schema = {"type": "object", "properties": {
        "intent": {"type": "string", "minLength": 1,
                   "maxLength": ACTION_INTENT_MAX_CHARS}},
        "required": ["intent"], "additionalProperties": False}
    if budget is not None:
        budget.consume("ui_action.intent_repair")
    evidence = {"original_user_source": original_source,
                "trigger": record.get("trigger"),
                "client_feedback": record.get("client_feedback"),
                "declared_inputs": action.get("inputs", []) if isinstance(action, Mapping) else [],
                "clipped_draft_diagnostic_only": prior}
    messages = [{"role": "system", "content": (
            "Reauthor one complete server-action description from the original user source. "
            "Preserve every distinct applicable data read and actual mutation belonging to this "
            "exact trigger. Do not combine a screen opening with later independent button actions. "
            "Do not add gameplay rules, APIs, costs, or numeric constraints. "
            "The old clipped draft is diagnostic, not evidence. Do not merely continue it. "
            "Use concise complete sentences, not a screen title, and finish the final clause. "
            "This is the executable semantic description, not a 160-character display label.")},
            {"role": "user", "content": json.dumps(evidence, ensure_ascii=False)}]

    def validate(answer):
        intent = _validate_native_arguments(answer, schema)["intent"]
        if (intent == prior or not _is_closed_reauthored_prose(intent, ACTION_INTENT_MAX_CHARS)
                or _is_model_protocol_contamination(intent)
                or invented_numeric_timing_fields(original_source, section="resources_and_ui",
                    concern="interactions", value={"interactions": [{"server_action": intent}]})):
            raise ValueError("UI_ACTION_INTENT_REPAIR_UNRESOLVED")
        return intent

    from .construction_journal import JournaledConstructionRouter
    if isinstance(router, JournaledConstructionRouter):
        return router.generate_validated_structured_data(
            "planner", messages, data_name="ui_action_intent_repair",
            parameters=schema, validate=validate)
    return validate(router.generate_structured_data(
        "planner", messages, data_name="ui_action_intent_repair", parameters=schema))


def _reauthor_nonverbatim_field(
    request: Any, *, concern: str, field: str, row_index: int,
    prefix: str, record: Mapping[str, Any], canonical_field: Mapping[str, Any],
    original_source: str, row_count: int = 1,
    all_rows: Sequence[Mapping[str, Any]] = (),
    transport_bounds: Mapping[str, int] | None = None,
) -> str:
    """Replace an unfinished model draft with a short, typed semantic atom.

    The previous retry strategy produced the same long prose under a 512-char
    storage cap, then tried another array of free-form clauses. This repeated
    truncation in unrelated concerns on a real 9B planner. Never re-sample that
    representation: use the single generic source-scoped proposition protocol
    instead, for both one-row and multirow concerns.
    """
    del prefix  # An unfinished model draft is not source evidence.
    from .worksheet_atomic_proposition import generate_atomic_semantic_field

    return generate_atomic_semantic_field(
        request, concern=concern, field=field, row_index=row_index,
        row_count=row_count, record=record, all_rows=all_rows or (record,),
        canonical_field=canonical_field, original_source=original_source,
        transport_bounds=transport_bounds,
    )


def _append_source_owned_tail(
    request: Any, *, concern: str, field: str, row_index: int,
    prefix: str, record: Mapping[str, Any], canonical_field: Mapping[str, Any],
    row_count: int = 1,
    all_rows: Sequence[Mapping[str, Any]] = (),
    transport_bounds: Mapping[str, int] | None = None,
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
            all_rows=all_rows, transport_bounds=transport_bounds,
        )
    Draft202012Validator(canonical_field).validate(joined)
    # A newly authored predicate may be a valid expression without punctuation;
    # never confuse English sentence markers with source/provenance evidence.
    return joined



def _literal_transport_saturated(value: Any, transport: Mapping[str, Any],
                                 canonical: Mapping[str, Any]) -> bool:
    """A literal has no sentence-termination syntax; only budget saturation counts."""
    if not isinstance(value, str) or transport.get("type") != "string":
        return False
    cap, maximum = transport.get("maxLength"), canonical.get("maxLength")
    return (type(cap) is int and type(maximum) is int and cap < maximum
            and cap - 4 <= len(value) <= cap
            and not any(k in transport or k in canonical
                        for k in ("enum", "const", "pattern")))


def _reauthor_unfinished_literal(
    request: Any, *, concern: str, field: str, row_index: int,
    record: Mapping[str, Any], canonical_field: Mapping[str, Any],
    prior: str,
) -> str:
    """Use one canonical exact-scalar transport instead of a prose-tail retry."""
    from .authored_structured_design import (
        _feature_original_source_text,
        _unresolved_authored_page,
    )
    from .fixed_template_generation import generate_fixed_template_value
    import json

    original = _feature_original_source_text(request.feature)
    if request.feature is not None and not original:
        raise ValueError("WORKSHEET_LITERAL_ORIGINAL_SOURCE_REQUIRED")
    if not callable(getattr(request.router, "generate_text", None)):
        raise ValueError("WORKSHEET_LITERAL_MODEL_UNAVAILABLE")
    schema = {
        "type": "object",
        "properties": {"value": dict(canonical_field)},
        "required": ["value"], "additionalProperties": False,
    }
    if request.budget is not None:
        request.budget.consume("structured.exact_literal_atom")
    evidence = {
        "original_user_source": original or request.prompt,
        "target": f"{request.section}.{concern}[{row_index}].{field}",
        "accepted_siblings": {k: v for k, v in record.items() if k != field},
        "clipped_draft_diagnostic": prior,
    }
    response = generate_fixed_template_value(
        request.router, "planner", (
            {"role": "system", "content": (
                "Supply one complete exact literal value for the target field. "
                "The earlier draft was clipped and must not be continued. "
                "Preserve the original user requirement and accepted sibling "
                "identities; do not invent unrelated behavior. This is a "
                "canonical scalar, not a narrative explanation."
            )},
            {"role": "user", "content": json.dumps(
                evidence, ensure_ascii=False, sort_keys=True, default=str,
            )},
        ), response_schema=schema, enable_tools=False,
    )
    value = response["value"]
    max_length = canonical_field.get("maxLength")
    authored_schema = {"properties": {concern: {"items": {
        "required": [field], "properties": {field: canonical_field},
    }}}}
    if (not isinstance(value, str) or not value.strip()
            or value != value.strip() or value == prior
            or (type(max_length) is int and len(value) >= max_length - 4)
            or _unresolved_authored_page(
                {concern: [{field: value}]}, authored_schema, section=request.section,
            )):
        raise ValueError(
            f"WORKSHEET_LITERAL_ATOM_UNRESOLVED: {request.section}.{concern}.{field}"
        )
    Draft202012Validator(canonical_field).validate(value)
    return value


def _reauthor_open_prose(
    request: Any, *, concern: str, field: str, row_index: int,
    record: Mapping[str, Any], canonical_field: Mapping[str, Any],
    all_rows: Sequence[Mapping[str, Any]],
) -> str:
    """Repair a genuinely unfinished statement without a character-bound retry.

    This is only reached for a lexical defect, never for a long valid string.
    The previous draft is not promoted into original-source evidence.
    """
    import json
    from .authored_structured_design import (
        _feature_original_source_text, _unresolved_authored_page,
    )
    from .fixed_template_generation import generate_fixed_template_value
    from .planning_timing_provenance import invented_numeric_timing_fields
    from .worksheet_atomic_proposition import stable_sibling_evidence

    original = _feature_original_source_text(request.feature)
    if request.feature is not None and not original:
        raise ValueError("WORKSHEET_SEMANTIC_ORIGINAL_SOURCE_REQUIRED")
    original = original or request.prompt
    siblings, _ = stable_sibling_evidence(
        record, field=field, section=request.section, concern=concern,
    )
    schema = {
        "type": "object", "properties": {"value": dict(canonical_field)},
        "required": ["value"], "additionalProperties": False,
    }
    if request.budget is not None:
        request.budget.consume("structured.open_prose_repair")
    answer = generate_fixed_template_value(
        request.router, "planner", (
            {"role": "system", "content": (
                "Reauthor one complete source-owned semantic field. Preserve "
                "all requirements and accepted sibling identities. Do not "
                "invent gameplay or external API facts. Return only the "
                "complete field, not a summary or an unfinished clause."
            )},
            {"role": "user", "content": json.dumps({
                "original_user_source": original,
                "target": f"{request.section}.{concern}[{row_index}].{field}",
                "accepted_siblings": siblings,
            }, ensure_ascii=False, default=str)},
        ),
        response_schema=schema, enable_tools=False,
    )
    value = answer["value"]
    authored = {concern: [{**record, field: value}]}
    projection = {"properties": {concern: {"items": {
        "required": [field], "properties": {field: canonical_field},
    }}}}
    if (not _is_closed_reauthored_prose(value, None)
            or _unresolved_authored_page(authored, projection, section=request.section)
            or invented_numeric_timing_fields(original, section=request.section,
                                              concern=concern, value=authored)):
        raise ValueError("WORKSHEET_OPEN_PROSE_UNRESOLVED: " + field)
    Draft202012Validator(canonical_field).validate(value)
    from .worksheet_row_identity import assert_repaired_row_is_distinct
    assert_repaired_row_is_distinct(
        all_rows, row_index=row_index, field=field, candidate=value,
    )
    return value


def complete_saturated_concern_rows(
    request: Any,
    concern: str,
    pages: Sequence[tuple[int, Sequence[str]]],
    rows: Sequence[Mapping[str, Any]],
    results: Sequence[tuple[int, Mapping[str, Any]]],
    *,
    adaptive_transport: bool = False,
    full_row_authored: bool = False,
    first_page_infers_count: bool = False,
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

    page_specs: dict[int, tuple[dict[str, Any], dict[str, Any]]] = {}
    transport_bounds: dict[str, int] = {}
    for index, projection in pages:
        if index not in by_index:
            raise ValueError("WORKSHEET_SEMANTIC_COMPLETION_PAGE_MISSING")
        # The first page may have been sized for several rows, even if the
        # model later returned one. Its original wire ceiling still applies.
        wire_count = None if first_page_infers_count and index == pages[0][0] else len(output_rows)
        if adaptive_transport:
            from .worksheet_atomic_chunker import (
                worksheet_adaptive_semantic_page_schema,
            )
            transport = worksheet_adaptive_semantic_page_schema(
                request.section, projection,
                record_counts={concern: wire_count},
            )
        else:
            transport = worksheet_chunk_schema(
                request.section, projection,
                record_counts={concern: wire_count},
            )
        canonical = worksheet_chunk_schema(
            request.section, projection,
            record_counts={concern: len(output_rows)},
            model_transport=False,
        )
        tfields = transport["properties"][concern]["items"]["properties"]
        cfields = canonical["properties"][concern]["items"]["properties"]
        if full_row_authored:
            from .worksheet_concern_batch_author import full_concern_page_fields

            tfields = full_concern_page_fields(request.section, concern, tfields, cfields)
        page_specs[index] = (tfields, canonical)
        for name, contract in tfields.items():
            if (contract.get("type") == "string"
                    and isinstance(contract.get("maxLength"), int)):
                transport_bounds[name] = contract["maxLength"]

    for index, projection in pages:
        tfields, canonical = page_specs[index]
        visible = by_index[index].get(concern)
        if not isinstance(visible, list) or len(visible) != len(output_rows):
            raise ValueError("WORKSHEET_SEMANTIC_COMPLETION_ROW_DRIFT")
        cfields = canonical["properties"][concern]["items"]["properties"]
        for row_index, row in enumerate(output_rows):
            for field in tfields:
                prior = row.get(field)
                observed_transport = tfields[field]
                from .token_budgeted_text import is_token_budgeted_text
                if is_token_budgeted_text(observed_transport):
                    from .worksheet_field_semantics import semantic_field_kind
                    from .worksheet_symbolic_expression import is_closed_symbolic_expression
                    role = semantic_field_kind(request.section, concern, field)
                    if role == "prose" and not _is_closed_reauthored_prose(prior, None):
                        if visible[row_index].get(field) != prior:
                            raise ValueError("WORKSHEET_SEMANTIC_COMPLETION_SOURCE_DRIFT")
                        finished = _reauthor_open_prose(
                            request, concern=concern, field=field, row_index=row_index,
                            record=row, canonical_field=cfields[field],
                            all_rows=output_rows,
                        )
                        row[field] = finished
                        visible[row_index][field] = finished
                        continue
                    if role != "symbolic" or is_closed_symbolic_expression(prior, None):
                        # No character-boundary heuristic. Other semantic
                        # checks remain in the authored-page validator.
                        continue
                # server_action is string | typed metadata. The generic
                # prose gate otherwise sees no top-level type/maxLength.
                if (request.section, concern, field) == ("resources_and_ui", "interactions", "server_action"):
                    from .authored_structured_design import _feature_original_source_text
                    cap = observed_transport.get("maxLength")
                    if ui_action_intent_needs_repair(row, transport_cap=cap):
                        if visible[row_index].get(field) != prior:
                            raise ValueError("WORKSHEET_SEMANTIC_COMPLETION_SOURCE_DRIFT")
                        original = _feature_original_source_text(request.feature)
                        if request.feature is not None and not original:
                            raise ValueError("UI_ACTION_INTENT_ORIGINAL_SOURCE_REQUIRED")
                        intent = repair_ui_action_intent(request.router, row,
                            original_source=original or request.prompt,
                            budget=request.budget, transport_cap=cap)
                        if isinstance(prior, Mapping):
                            from .typed_action_authoring import ensure_action_display_label
                            finished = ensure_action_display_label(request.router, row,
                                {**prior, "intent": intent}, budget=request.budget,
                                requested_prompt=original or request.prompt)
                        else:
                            finished = intent
                        row[field] = finished
                        visible[row_index][field] = finished
                    continue
                from .worksheet_field_semantics import semantic_field_kind
                role = semantic_field_kind(request.section, concern, field)
                from .worksheet_symbolic_expression import (
                    symbolic_expression_requires_reauthor,
                )
                needs = (
                    symbolic_expression_requires_reauthor(
                        prior, observed_transport, cfields[field],
                    ) if role == "symbolic" else (
                        _literal_transport_saturated(
                            prior, observed_transport, cfields[field],
                        ) if role == "literal" else _needs_completion(
                            prior, observed_transport, cfields[field],
                        )
                    )
                )
                if needs:
                    if visible[row_index].get(field) != prior:
                        raise ValueError(
                            "WORKSHEET_SEMANTIC_COMPLETION_SOURCE_DRIFT")
                    if role == "symbolic":
                        from .authored_structured_design import (
                            _feature_original_source_text,
                        )
                        from .worksheet_symbolic_expression import (
                            author_symbolic_expression,
                        )
                        original_span = _feature_original_source_text(
                            request.feature
                        )
                        if request.feature is not None and not original_span:
                            raise ValueError(
                                "WORKSHEET_SYMBOLIC_ORIGINAL_SOURCE_REQUIRED"
                            )
                        finished = author_symbolic_expression(
                            request, concern=concern, field=field,
                            row_index=row_index, record=row,
                            all_rows=output_rows,
                            canonical_field=cfields[field],
                            original_source=original_span or request.prompt,
                            transport_bounds=transport_bounds,
                        )
                    elif role == "prose":
                        finished = _append_source_owned_tail(
                            request, concern=concern, field=field,
                            row_index=row_index, prefix=prior,
                            record=row, canonical_field=cfields[field],
                            row_count=len(output_rows),
                            all_rows=output_rows,
                            transport_bounds=transport_bounds,
                        )
                    elif role == "literal":
                        finished = _reauthor_unfinished_literal(
                            request, concern=concern, field=field,
                            row_index=row_index, record=row,
                            canonical_field=cfields[field], prior=prior,
                        )
                    else:
                        raise ValueError(
                            "WORKSHEET_TYPED_ATOM_UNRESOLVED: "
                            + request.section + "." + concern + "." + field
                            + " role=" + role
                        )
                    row[field] = finished
                    visible[row_index][field] = finished
        Draft202012Validator(canonical).validate(by_index[index])
    return output_rows, output_results
