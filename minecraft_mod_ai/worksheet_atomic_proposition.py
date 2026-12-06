"""Bounded semantic atoms for source-anchored model-authored worksheet prose.

A canonical worksheet string is *storage*, not a license to ask a small model
for 512 characters of feature narrative. Transport a single independently
checkable assertion instead: a record-owned subject, relation and object.
The host, not the model, renders and validates the stored string.

This module does not decide Minecraft mechanics, invent defaults, extend the
original user request, or claim that a model statement is source-verified.
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from copy import deepcopy
from typing import Any

from jsonschema import Draft202012Validator

# The entire projected assertion is < 400 characters, comfortably under the
# canonical 512-char storage bound. None of the atoms may consume that cap.
_ATOM_CAPS = {"subject": 72, "relation": 88, "object": 160}
_TRAILING_CONNECTIVES = frozenset({
    "and", "or", "not", "because", "while", "when", "if",
    "is", "are", "was", "were", "a", "an", "the", "to", "of", "by",
})

# The host owns structural roles in its existing canonical record schema.
# These roles do not depend on the user's prompt or on model-chosen prose.
# In an interface record, the consumer receives input and the producer
# provides output. Descriptive text must not silently assign a port to a
# different module. Other record families retain their own source scope.
_ATOM_SUBJECT_BINDINGS = {
    ("behavior_contract", "actors", "role"): "name",
    ("behavior_contract", "actors", "authority"): "name",
    ("integration", "module_interfaces", "input"): "consumer",
    ("integration", "module_interfaces", "output"): "producer",
}


def atomic_proposition_schema(
    anchors: Sequence[str], *,
    bound_subject: str | None = None,
    bound_basis: str | None = None,
) -> dict[str, Any]:
    """Prove a provenance *reference*, and constrain three small text atoms.

    The reference is a host-owned existing field key, not a model-supplied
    excerpt or a claim of semantic entailment. 'original_user_source' is the
    only allowed basis when no valid sibling is available.
    """
    allowed = tuple(dict.fromkeys(str(x) for x in anchors if str(x)))
    if not allowed:
        allowed = ("original_user_source",)
    if bound_basis is not None:
        if bound_basis not in allowed:
            raise ValueError("WORKSHEET_ATOM_BOUND_BASIS_MISSING")
        allowed = (bound_basis,)
    if bound_subject is not None and (
        not bound_subject or len(bound_subject) > _ATOM_CAPS["subject"]
    ):
        raise ValueError("WORKSHEET_ATOM_BOUND_SUBJECT_UNREPRESENTABLE")
    schema = {
        "type": "object",
        "properties": {
            "basis": {"type": "string", "enum": list(allowed)},
            **{
                name: {"type": "string", "minLength": 1, "maxLength": cap}
                for name, cap in _ATOM_CAPS.items()
            },
        },
        "required": ["basis", *_ATOM_CAPS],
        "additionalProperties": False,
    }
    if bound_subject is not None:
        schema["properties"]["subject"]["enum"] = [bound_subject]
    from .model_output_atomicity_contract import (
        assert_atomic_model_schema, effective_structured_output_token_ceiling,
    )
    assert_atomic_model_schema(
        schema, surface="worksheet generic semantic proposition",
    )
    effective_structured_output_token_ceiling(schema, absolute_ceiling=None)
    return schema


def render_atomic_proposition(
    response: Any, schema: Mapping[str, Any],
    canonical_field: Mapping[str, Any],
) -> str | None:
    """Validate and render an entire relation, not three independent sentences.

    A relation may legitimately end in 'to', 'of', 'if', or a copula because
    the object completes its grammar. Independently rejecting that connector
    falsely invalidates complete records. Require a closed subject/object
    and a host-owned canonical scalar without silently clipping content.
    """
    if not isinstance(response, Mapping):
        return None
    if not Draft202012Validator(schema).is_valid(response):
        return None
    from .authored_structured_design import (
        _is_model_protocol_contamination, _UNAUTHORED_TEXT,
    )
    from .worksheet_semantic_completion import _is_closed_reauthored_prose

    pieces = []
    for name, cap in _ATOM_CAPS.items():
        value = response[name]
        if not isinstance(value, str) or value != value.strip() or not value:
            return None
        text = value.rstrip(".!?。！？").rstrip()
        if not text or text.endswith((",", ":", ";", "-", "/", "(", "[", "{", "\\")):
            return None
        # Subject and relation are fragments whose right edge is not the
        # sentence boundary. The final object can prove lexical closure.
        if name == "object":
            if not _is_closed_reauthored_prose(value, cap):
                return None
        elif len(value) == cap:
            return None
        # Long repeated decoder fill is not a semantic fact. This gate is
        # independent of field name, prompt, language and the three-character
        # margin that falsely rejected complete linked relations.
        if re.search(r"(.)\1{23,}", value):
            return None
        last = text.rsplit(None, 1)[-1].casefold()
        if (name != "relation" and last in _TRAILING_CONNECTIVES
                or value.casefold() in _UNAUTHORED_TEXT
                or _is_model_protocol_contamination(value)):
            return None
        # Only the final object must close a proposition. A relation is
        # deliberately open at its right edge because its object follows.
        pieces.append(text)
    candidate = " ".join(pieces)
    if not candidate.endswith((".", "!", "?", "。", "！", "？")):
        candidate += "."
    if (len(candidate) >= 400
            or not Draft202012Validator(canonical_field).is_valid(candidate)):
        return None
    return candidate


def stable_sibling_evidence(
    record: Mapping[str, Any], *,
    field: str,
    transport_bounds: Mapping[str, int] | None = None,
    section: str | None = None,
    concern: str | None = None,
) -> tuple[dict[str, Any], tuple[str, ...]]:
    """Use actual decoder bounds when known; do not guess a 128-char cutoff.

    Candidate sibling records are *model authored*, never certified user
    source. A complete description can reach its bound. Identity fragments
    at a decoder boundary are still excluded as potentially clipped.
    """
    from .authored_structured_design import _is_model_protocol_contamination
    from .planning_detail_slots import DETAIL_RECORDS
    from .worksheet_semantic_completion import _is_closed_reauthored_prose
    from .worksheet_field_semantics import semantic_field_kind

    accepted: dict[str, Any] = {}
    excluded = []
    known = DETAIL_RECORDS.get(section, {}).get(concern, "").split()
    for key, value in record.items():
        if key == field:
            continue
        if isinstance(value, str):
            cap = (transport_bounds or {}).get(key)
            prose = key in known and semantic_field_kind(section, concern, key) == "prose"
            limit = cap if prose and isinstance(cap, int) and len(value) <= cap else 512
            if (not value.strip() or _is_model_protocol_contamination(value)
                    or not _is_closed_reauthored_prose(value, limit)
                    or (not prose and isinstance(cap, int) and len(value) >= cap - 3)):
                excluded.append(str(key))
                continue
        accepted[str(key)] = deepcopy(value)
    return accepted, tuple(excluded)


def render_semantic_evidence(
    request: Any, *, concern: str, field: str, row_index: int,
    row_count: int, record: Mapping[str, Any],
    all_rows: Sequence[Mapping[str, Any]],
    original_source: str,
    transport_bounds: Mapping[str, int] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Preserve row identity and original user scope without echoing old drafts."""
    if not original_source.strip():
        raise ValueError("WORKSHEET_ATOM_ORIGINAL_SOURCE_REQUIRED")
    if row_count < 1 or row_index < 0 or row_index >= row_count:
        raise ValueError("WORKSHEET_ATOM_ROW_INDEX_INVALID")
    if len(all_rows) != row_count:
        raise ValueError("WORKSHEET_ATOM_ROW_COUNT_DRIFT")
    siblings, excluded = stable_sibling_evidence(
        record, field=field, transport_bounds=transport_bounds,
        section=request.section, concern=concern,
    )
    from .worksheet_row_identity import semantic_repair_row_scope
    if dict(record) != dict(all_rows[row_index]):
        raise ValueError("WORKSHEET_ATOM_ROW_SOURCE_DRIFT")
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
        raise ValueError("WORKSHEET_ATOM_ROW_IDENTITY_UNPROVEN") from exc
    feature = getattr(request, "feature", None)
    statement = (
        feature.get("statement")
        if isinstance(feature, Mapping) and isinstance(
            feature.get("statement"), str
        )
        else None
    )
    from .task_template_catalog import load_record_template
    template = load_record_template(
        f"feature/{request.section}/{concern}"
    )
    anchors = list(siblings) or ["original_user_source"]
    from .worksheet_field_semantics import (
        semantic_consequence_anchor, semantic_origin_anchor,
    )
    causal_anchor = semantic_consequence_anchor(
        request.section, concern, field, siblings,
    )
    origin_anchor = semantic_origin_anchor(
        request.section, concern, field, siblings,
    )
    role = _ATOM_SUBJECT_BINDINGS.get((request.section, concern, field))
    bound_subject = None
    if role is not None:
        # Host row shape supplies these edges. If the model clipped or omitted
        # the owner we must rebuild the record, not hallucinate a new port.
        value = siblings.get(role)
        if not isinstance(value, str) or not value.strip():
            binding = "ACTOR_IDENTITY" if request.section == "behavior_contract" else "INTERFACE_OWNER"
            raise ValueError(
                f"WORKSHEET_ATOM_{binding}_UNPROVEN: "
                + request.section + "." + concern + "." + field
            )
        bound_subject = value
    evidence = {
        "original_user_source": original_source,
        "active_feature_statement": statement,
        "section": request.section,
        "concern": concern,
        "field": field,
        "host_record_index": row_index,
        "host_record_count": row_count,
        "accepted_sibling_candidates": siblings,
        "excluded_unfinished_sibling_fields": excluded,
        "host_row_disambiguation": row_scope,
        "concern_task": template.get("task", ""),
        "concern_rules": template.get("rules", ()),
        "field_semantic_relation": (
            "consequence_of_existing_guard" if causal_anchor
            else "origin_of_value" if origin_anchor
            else "source_scoped_proposition"
        ),
    }
    if (request.section == "algorithm"
            and concern == "atomic_mutations" and field == "mutations"):
        # The field contains one or more state edits, not a literal ABI
        # symbol and not an unlimited narrative. Keep each edit independent.
        from .worksheet_mutation_effects import mutation_edits_schema
        return evidence, mutation_edits_schema()
    if causal_anchor:
        from .worksheet_causal_effects import causal_effects_schema
        return evidence, causal_effects_schema(causal_anchor)
    if origin_anchor:
        from .worksheet_value_origins import value_origin_schema
        return evidence, value_origin_schema(origin_anchor)
    return evidence, atomic_proposition_schema(
        anchors, bound_subject=bound_subject, bound_basis=role,
    )


def generate_atomic_semantic_field(
    request: Any, *, concern: str, field: str, row_index: int,
    row_count: int, record: Mapping[str, Any],
    all_rows: Sequence[Mapping[str, Any]],
    canonical_field: Mapping[str, Any],
    original_source: str,
    transport_bounds: Mapping[str, int] | None = None,
) -> str:
    """One source-scoped proposition, one bounded planner call, one validation.

    This is not another free-form completion retry. On failure the batch is
    rejected as a whole; a later independent source/representation review is
    required rather than repeating the same unconstrained generation.
    """
    from .fixed_template_generation import generate_fixed_template_value
    from .llama_finish_reason_contract import (
        CONTEXT_PRESSURE, OUTPUT_EXHAUSTED, completion_boundary_error,
    )
    from .model_output_atomicity_contract import (
        effective_structured_output_token_ceiling,
    )
    from .model_reasoning import repair_reasoning_scope
    from .planning_timing_provenance import invented_numeric_timing_fields
    from .structured_output import StructuredOutputValidationError
    from .authored_structured_design import _unresolved_authored_page
    if (canonical_field.get("type") != "string"
            or any(flag in canonical_field for flag in ("const", "enum", "pattern"))
            or ("maxLength" in canonical_field and canonical_field["maxLength"] < 400)):
        raise ValueError("WORKSHEET_ATOM_NONPROSE_FIELD")
    if not any(callable(getattr(request.router, name, None)) for name in (
        "generate_structured_data", "generate_text", "generate_tool_decision",
    )):
        raise ValueError("WORKSHEET_SEMANTIC_REAUTHOR_MODEL_UNAVAILABLE")

    evidence, schema = render_semantic_evidence(
        request, concern=concern, field=field, row_index=row_index,
        row_count=row_count, record=record, all_rows=all_rows,
        original_source=original_source, transport_bounds=transport_bounds,
    )
    if request.budget is not None:
        request.budget.consume(
            f"structured.{request.section}.atomic_semantic_proposition"
        )
    is_causal = "effects" in schema["properties"]
    is_origin = "kind" in schema["properties"]
    is_mutation = "edits" in schema["properties"]
    if is_mutation:
        semantic_instruction = (
            "Author concrete state writes as typed operations, never a "
            "narrative. Every edit MUST name a specific mutable target "
            "identifier (not a system, class or feature title), choose one "
            "operation from the host enum, and provide a short VALUE/SOURCE "
            "identifier as operand when required (otherwise empty string). "
            "The operand is an identifier or scalar value, NOT prose. "
            "Capture distinct source-required state changes separately; "
            "do not silently collapse writes into one generic operation. "
            "Never continue a clipped draft, invent a state variable/API, "
            "or treat a prior generated description as original source."
        )
    elif is_causal:
        semantic_instruction = (
            "The existing guarded condition is already stored in another "
            "field. Author ONLY the resulting state changes, rejections, "
            "preserved state and observable feedback as distinct short effect "
            "statements. Do not restate the condition or entire feature. "
            "One effect is one consequence; return all necessary distinct "
            "consequences, without placeholders. The basis is the host-owned "
            "preceding guard field, not external evidence."
        )
    elif is_origin:
        semantic_instruction = (
            "Specify the actual source of the generated or derived value, "
            "not which module owns it. Choose its origin kind, a concrete "
            "source reference and derivation rule separately. Never invent "
            "external API facts. Return only the bounded typed origin."
        )
    else:
        semantic_instruction = (
            "Produce exactly one concise source-scoped assertion for the "
            "named worksheet field. Return subject, relation and object "
            "as separate atomic parts, not a whole-feature narrative or "
            "an extension of a clipped draft. Basis selects an existing "
            "sibling key or original_user_source; a sibling is prior model "
            "design, never proof that the user requested it."
        )
    try:
        with repair_reasoning_scope():
            answer = generate_fixed_template_value(
                request.router, "planner", (
                    {"role": "system", "content": (
                        semantic_instruction
                        + " Never invent external API facts or numeric gameplay "
                        "constraints. Return only the constrained JSON object."
                    )},
                    {"role": "user", "content": json.dumps(
                        evidence, ensure_ascii=False, sort_keys=True,
                        default=str,
                    )},
                ),
                response_schema=schema,
                media_paths=getattr(request, "media_paths", ()),
                enable_tools=False,
                description="Author one typed bounded semantic fact.",
                output_token_ceiling=effective_structured_output_token_ceiling(
                    schema, absolute_ceiling=None,
                ),
                allow_repair_reasoning=True,
            )
    except StructuredOutputValidationError as exc:
        raise ValueError(
            "WORKSHEET_ATOM_UNRESOLVED: invalid structured model result"
        ) from exc
    except Exception as exc:
        boundary = completion_boundary_error(exc)
        if boundary is not None and boundary.kind in {
            CONTEXT_PRESSURE, OUTPUT_EXHAUSTED,
        }:
            raise ValueError(
                "WORKSHEET_ATOM_UNRESOLVED: model transport exhausted"
            ) from exc
        raise
    if is_mutation:
        from .worksheet_mutation_effects import render_mutation_edits
        candidate = render_mutation_edits(answer, schema, canonical_field)
    elif is_causal:
        from .worksheet_causal_effects import render_causal_effects
        anchor = schema["properties"]["basis"]["enum"][0]
        antecedent = evidence["accepted_sibling_candidates"][anchor]
        candidate = render_causal_effects(
            answer, schema, canonical_field, antecedent=antecedent,
        )
    elif is_origin:
        from .worksheet_value_origins import render_value_origin
        owner = schema["properties"]["basis"]["enum"][0]
        candidate = render_value_origin(
            answer, schema, canonical_field,
            owner_evidence=evidence["accepted_sibling_candidates"][owner],
        )
    else:
        candidate = render_atomic_proposition(answer, schema, canonical_field)
    if candidate is None:
        raise ValueError(
            "WORKSHEET_ATOM_UNRESOLVED: "
            + (
                "mutation edits incomplete" if is_mutation
                else "causal effects incomplete" if is_causal
                else "value source unresolved" if is_origin
                else "atom is incomplete"
            )
        )
    from .worksheet_row_identity import assert_repaired_row_is_distinct
    try:
        assert_repaired_row_is_distinct(
            all_rows, row_index=row_index, field=field, candidate=candidate,
        )
    except ValueError as exc:
        raise ValueError("WORKSHEET_ATOM_ROW_COLLISION") from exc
    if _unresolved_authored_page(
        {concern: [{field: candidate}]},
        {"properties": {concern: {"items": {
            "required": [field],
            "properties": {field: canonical_field},
        }}}},
        section=request.section,
    ):
        raise ValueError("WORKSHEET_ATOM_UNRESOLVED: unauthored semantic field")
    if invented_numeric_timing_fields(
        original_source, section=request.section, concern=concern,
        value={concern: [{**record, field: candidate}]},
    ):
        raise ValueError("WORKSHEET_ATOM_UNRESOLVED: unsupported timing")
    return candidate


__all__ = [
    "atomic_proposition_schema", "render_atomic_proposition",
    "stable_sibling_evidence", "render_semantic_evidence",
    "generate_atomic_semantic_field",
]
