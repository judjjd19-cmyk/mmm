from __future__ import annotations

"""Canonical structured authored-design contract.

The model authors fixed concern records. Markdown is a deterministic projection for
human review and provenance only; executable production consumes the records.
"""

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from .execution_contract_policy import PLANNER_CONCERN_MAX_RECORDS
from .model_reasoning import repair_reasoning_scope
from .planning_detail_slots import DETAIL_RECORDS
from .planning_detail_template import WORKSHEET_SECTIONS, worksheet_section_schema
from .worksheet_row_identity import compact_identical_completed_rows


# The host-owned baseline lives with the canonical section schema.
# The legacy local name remains an alias for existing authoring call sites.
from .planning_detail_template import CORE_REQUIRED_CONCERNS as _CORE_REQUIRED_CONCERNS


def _canonical_section_schema(section: str, value: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Preserve planner transport limits, not on accumulated host state."""
    from .request_record_ownership import accumulated_record_schema

    schema = worksheet_section_schema(section)
    if section == "state_model" and isinstance(value, Mapping):
        from .planning_detail_slots import specification_schema
        from .structured_state_runtime import StateSymbolTable

        specification = value.get("specification")
        if isinstance(specification, Mapping):
            variables = specification.get("variables", ())
            if isinstance(variables, (list, tuple)):
                schema["properties"]["specification"] = specification_schema(
                    section, state_symbols=StateSymbolTable(variables),
                )
    return accumulated_record_schema(
        schema, DETAIL_RECORDS[section], section=section,
    )


def normalize_structured_sections(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    if not raw:
        return {}
    if not isinstance(raw, Mapping):
        raise ValueError("AUTHORED_STRUCTURED_DESIGN: sections must be an object")
    unknown = set(raw) - set(WORKSHEET_SECTIONS)
    if unknown:
        raise ValueError(
            "AUTHORED_STRUCTURED_DESIGN: unknown sections: "
            + ", ".join(sorted(str(item) for item in unknown))
        )

    normalized: dict[str, Any] = {}
    for section in WORKSHEET_SECTIONS:
        if section not in raw:
            continue
        value = raw[section]
        if not isinstance(value, Mapping):
            raise ValueError(
                f"AUTHORED_STRUCTURED_DESIGN: {section} must be an object"
            )
        schema = _canonical_section_schema(section, value)
        error = next(
            Draft202012Validator(schema).iter_errors(value),
            None,
        )
        if error is not None:
            path = ".".join(str(part) for part in error.absolute_path)
            raise ValueError(
                f"AUTHORED_STRUCTURED_DESIGN: {section}.{path}: {error.message}"
            )
        if section == "state_model":
            from .structured_state_runtime import validate_structured_state_section

            try:
                validate_structured_state_section(value["specification"])
            except ValueError as exc:
                raise ValueError(
                    "AUTHORED_STRUCTURED_DESIGN: state_model is outside the "
                    f"host-compiled state DSL: {exc}"
                ) from exc
        if section == "resources_and_ui":
            from .typed_action_authoring import validate_action_metadata
            for row in value["specification"].get("interactions", ()):
                if isinstance(row.get("server_action"), Mapping):
                    validate_action_metadata(row["server_action"])
        normalized[section] = deepcopy(dict(value))
    return normalized


def structured_sections_sha256(
    sections: Mapping[str, Any] | None,
) -> str:
    """Hash the canonical structured authored-design authority.

    Producers, consumers, and tests must use this helper so normalization and
    serialization cannot drift independently.
    """
    normalized = normalize_structured_sections(sections)
    payload = json.dumps(
        normalized,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def active_concern_records(
    sections: Mapping[str, Any] | None,
    section: str,
) -> dict[str, list[dict[str, Any]]]:
    normalized = normalize_structured_sections(sections)
    row = normalized.get(section)
    if not isinstance(row, Mapping):
        return {}
    specification = row.get("specification")
    if not isinstance(specification, Mapping):
        return {}

    result: dict[str, list[dict[str, Any]]] = {}
    for concern in DETAIL_RECORDS.get(section, {}):
        value = specification.get(concern)
        if not isinstance(value, list) or not value:
            continue
        records = [
            deepcopy(dict(item))
            for item in value
            if isinstance(item, Mapping)
        ]
        if records:
            result[concern] = records
    return result


def _projection_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (Mapping, list, tuple)):
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    return " ".join(
        str(value).replace("\r", " ").replace("\n", " ").split()
    )


def _projection_record(
    record: Mapping[str, Any],
    *,
    fields: Sequence[str],
) -> dict[str, Any]:
    """Project declared worksheet fields without flattening their values.

    Executable fields such as guard, condition and mutation contain nested typed
    IR where keys such as kind legitimately repeat. The human Markdown projection
    therefore treats each declared worksheet field as one opaque canonical value.
    Legacy wrapper mappings are traversed only to locate a declared field.
    """

    wanted = {str(field) for field in fields}
    result: dict[str, Any] = {}

    def visit(value: Mapping[str, Any]) -> None:
        for raw_key, item in value.items():
            key = str(raw_key)
            if key in wanted:
                if key in result:
                    raise ValueError(
                        "AUTHORED_STRUCTURED_DESIGN: duplicate projected field "
                        f"{key!r}"
                    )
                result[key] = deepcopy(item)
                continue
            if isinstance(item, Mapping):
                visit(item)

    visit(record)
    return result

def render_structured_sections(sections: Mapping[str, Any]) -> str:
    normalized = normalize_structured_sections(sections)
    lines: list[str] = []
    for section in WORKSHEET_SECTIONS:
        records_by_concern = active_concern_records(normalized, section)
        if not records_by_concern:
            continue
        lines.append(f"## {section}")
        for concern, columns in DETAIL_RECORDS[section].items():
            records = records_by_concern.get(concern)
            if not records:
                continue
            fields = tuple(columns.split())
            lines.append(f"- {concern}: {' '.join(fields)}")
            for index, record in enumerate(records, start=1):
                projected = _projection_record(record, fields=fields)
                parts = [
                    f"{field}={_projection_text(projected.get(field, ''))}"
                    for field in fields
                ]
                lines.append(f"  - record_{index}: " + "; ".join(parts))
        lines.append("")
    return "\n".join(lines).rstrip()


def _authored_chunk_messages(
    prompt: str,
    *,
    section: str,
    chunk_index: int,
    chunk_count: int,
    concerns: Sequence[str],
    completed: Mapping[str, Mapping[str, Any]],
    state_symbols: Any = None,
    section_context: Mapping[str, Any] | None = None,
    record_counts: Mapping[str, int | None] | None = None,
) -> tuple[dict[str, str], ...]:
    from .planning_section_dependencies import SECTION_DEPENDENCIES
    from .worksheet_atomic_chunker import worksheet_chunk_prompt

    dependencies = {
        dependency: deepcopy(completed[dependency])
        for dependency in SECTION_DEPENDENCIES.get(section, ())
        if dependency in completed
    }
    prerequisite_text = (
        json.dumps(
            dependencies,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        if dependencies
        else "{}"
    )

    user_parts = [
        "User request:\n" + prompt,
        "Canonical prerequisite sections:\n" + prerequisite_text,
    ]
    # Use the same canonical concern definition for initial authoring,
    # continuation adjudication and targeted repair. Previously first-page
    # generation received only field names; the later audit alone received
    # concern semantics and repeatedly contradicted an already-accepted row.
    from .task_template_catalog import load_record_template
    if len(concerns) != 1:
        raise ValueError("AUTHORED_CHUNK_ONE_CONCERN_REQUIRED")
    concern = str(concerns[0])
    contract = load_record_template(f"feature/{section}/{concern}")
    user_parts.append(
        "Active concern semantic contract (applies to this record only):\n"
        + json.dumps({
            "task": contract.get("task", ""),
            "rules": contract.get("rules", ()),
        }, ensure_ascii=False, sort_keys=True)
    )
    if state_symbols:
        symbols_text = (
            state_symbols.prompt_text()
            if hasattr(state_symbols, "prompt_text")
            else str(state_symbols)
        )
        if symbols_text:
            user_parts.append(symbols_text)
    if section_context:
        context_text = json.dumps(
            section_context,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        user_parts.append(f"Canonical {section} records authored so far:\n{context_text}")
        user_parts.append(
            "If section context contains accepted_prior_records, those are COMPLETE "
            "previous record pages, not output rows: author only distinct NEW records "
            "for this page. If the active concern appears directly in section context, "
            "those are incomplete rows in THIS page: preserve their row count and "
            "order while filling the remaining projected fields."
        )
    if section_context and section_context.get("uncovered_source_action"):
        user_parts.append(
            "A separate source-coverage review identified the following still "
            "unimplemented action. Author a distinct record implementing that "
            "action; do not restate any accepted or rejected record:\n"
            + json.dumps(
                section_context["uncovered_source_action"],
                ensure_ascii=False, sort_keys=True,
            )
        )
    user_parts.append(
        worksheet_chunk_prompt(
            section,
            chunk_index,
            chunk_count,
            concerns,
            record_counts=record_counts,
        )
    )

    return (
        {
            "role": "system",
            "content": (
                "Author one bounded piece of the game design directly into the host-owned "
                "canonical record template. Make concrete design choices from the user's "
                "request; do not summarize a separate Markdown draft and do not defer semantic "
                "work to production. Preserve prerequisite records exactly where they constrain "
                "this chunk. Do not invent external API symbols, repository facts, versions, "
                "or evidence identifiers. Return only the fixed structured payload requested "
                "by the host."
            ),
        },
        {
            "role": "user",
            "content": "\n\n".join(user_parts),
        },
    )



def _authored_cardinality_messages(
    prompt: str,
    *,
    section: str,
    concern: str,
    completed: Mapping[str, Mapping[str, Any]],
    state_symbols: Any = None,
    section_context: Mapping[str, Any] | None = None,
) -> tuple[dict[str, str], ...]:
    from .planning_section_dependencies import SECTION_DEPENDENCIES
    from .worksheet_atomic_chunker import worksheet_concern_cardinality_prompt

    dependencies = {
        dependency: deepcopy(completed[dependency])
        for dependency in SECTION_DEPENDENCIES.get(section, ())
        if dependency in completed
    }
    user_parts = [
        "User request:\n" + prompt,
        "Canonical prerequisite sections:\n"
        + json.dumps(
            dependencies,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ),
    ]
    if state_symbols:
        symbols_text = (
            state_symbols.prompt_text()
            if hasattr(state_symbols, "prompt_text")
            else str(state_symbols)
        )
        if symbols_text:
            user_parts.append(symbols_text)
    if section_context:
        user_parts.append(
            f"Canonical {section} records authored so far:\n"
            + json.dumps(
                section_context,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        )
    user_parts.append(
        worksheet_concern_cardinality_prompt(section, concern)
    )
    return (
        {
            "role": "system",
            "content": (
                "Choose how many NEW records the declared concern needs in its "
                "NEXT transport page, from zero through the page capacity. "
                "This is NOT the total feature cardinality. Never stop merely "
                "because a previous page had fewer than four records. Zero "
                "means all source-required records for this concern are already "
                "represented. Do not invent work or repeat accepted records. "
                "The host owns continuation and merges all accepted pages."
            ),
        },
        {
            "role": "user",
            "content": "\n\n".join(user_parts),
        },
    )


def _generate_concern_record_count(
    router: Any,
    prompt: str,
    *,
    section: str,
    concern: str,
    completed: Mapping[str, Mapping[str, Any]],
    state_symbols: Any = None,
    section_context: Mapping[str, Any] | None = None,
) -> int:
    from .fixed_template_generation import generate_fixed_template_value
    from .worksheet_atomic_chunker import worksheet_concern_cardinality_schema

    schema = worksheet_concern_cardinality_schema(section, concern)
    value = generate_fixed_template_value(
        router,
        "planner",
        _authored_cardinality_messages(
            prompt,
            section=section,
            concern=concern,
            completed=completed,
            state_symbols=state_symbols,
            section_context=section_context,
        ),
        response_schema=schema,
        media_paths=(),
        enable_tools=False,
        description=f"Choose bounded record cardinality for {section}.{concern}.",
    )
    if not isinstance(value, Mapping):
        raise ValueError(
            f"AUTHORED_STRUCTURED_DESIGN: cardinality for {section}.{concern} must be an object"
        )
    try:
        result = int(value["record_count"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(
            f"AUTHORED_STRUCTURED_DESIGN: invalid cardinality for {section}.{concern}"
        ) from exc
    if result < 0 or result > PLANNER_CONCERN_MAX_RECORDS:
        raise ValueError(
            f"AUTHORED_STRUCTURED_DESIGN: cardinality for {section}.{concern} "
            f"is outside 0..{PLANNER_CONCERN_MAX_RECORDS}: {result}"
        )
    return result

# Estimates larger than this execution admission window require source-gap
# receipts, not an arbitrary semantic cardinality cap. Scoped real features
# always use receipts. The review limit is an execution safety boundary:
# exhausting it fails explicitly instead of publishing a partial worksheet.
_CONTINUATION_UNREVIEWED_WINDOW = 32 * PLANNER_CONCERN_MAX_RECORDS
_CONTINUATION_REVIEW_LIMIT = 128


def _feature_scope_context(feature: Mapping[str, Any] | None) -> dict[str, str]:
    if not isinstance(feature, Mapping):
        return {}
    statement = feature.get("statement")
    if not isinstance(statement, str) or not statement.strip():
        return {}
    return {
        "requirement_id": str(feature.get("requirement_id", "")),
        "active_statement": statement.strip(),
    }


def _generate_concern_additional_record_total(
    router: Any,
    prompt: str,
    *,
    section: str,
    concern: str,
    completed: Mapping[str, Mapping[str, Any]],
    first_rows: Sequence[Mapping[str, Any]],
    state_symbols: Any = None,
    section_context: Mapping[str, Any] | None = None,
    original_source_text: str | None = None,
    feature: Mapping[str, Any] | None = None,
) -> int:
    """Freeze a finite semantic total after the first bounded transport page.

    The previous 'while model says more' protocol had no termination proof:
    a small model could keep requesting another 1..4 records forever while
    never seeing older pages. One host-frozen total means all subsequent pages
    are generated with deterministic row indices, with no dynamic loop count.
    The decimal string avoids an artificial four-record ceiling.
    """
    from .fixed_template_generation import generate_fixed_template_value
    from .planning_section_dependencies import SECTION_DEPENDENCIES
    from .task_template_catalog import load_record_template

    from .source_cardinality_authority import (
        source_record_count_schema, validate_source_record_total,
    )
    source_request = str(original_source_text or prompt).strip()
    schema = {
        "type": "object",
        "properties": {"additional_records": source_record_count_schema()},
        "required": ["additional_records"],
        "additionalProperties": False,
    }
    prerequisites = {
        key: completed[key]
        for key in SECTION_DEPENDENCIES.get(section, ())
        if key in completed
    }
    # Never copy a growing host ledger or unrelated worksheet sections into
    # the count request. The original scope, current concern and first page
    # are the semantic evidence the model needs for this decision.
    concern_template = load_record_template(f"feature/{section}/{concern}")
    # The model-authored feature summary is not the authority for extra
    # user-requested work. Count candidate concern rows from original source
    # and already accepted canonical records, never from a paraphrased feature.
    evidence = {
        "source_request": source_request,
        "section": section,
        "concern": concern,
        "concern_fields": DETAIL_RECORDS[section][concern].split(),
        "concern_contract": {
            "task": concern_template.get("task", ""),
            "rules": concern_template.get("rules", ()),
        },
        "already_authored": len(first_rows),
        "first_page_records": list(first_rows),
        "prerequisites": prerequisites,
    }
    scope_context = _feature_scope_context(feature)
    if scope_context:
        evidence["active_feature_scope"] = scope_context
    if section_context:
        evidence["other_accepted_concerns"] = dict(section_context)
    if state_symbols:
        evidence["state_symbols"] = (
            state_symbols.prompt_text()
            if hasattr(state_symbols, "prompt_text")
            else str(state_symbols)
        )
    answer = generate_fixed_template_value(
        router, "planner", (
            {"role": "system", "content": (
                "Choose a FINITE number of ADDITIONAL records whose actual "
                "fields and task belong to ONLY THE NAMED CONCERN. Apply the "
                "concern_contract and accepted first-page records before "
                "counting. This is a model estimate, never proof of unfulfilled "
                "source requirements. One missing downstream result, state "
                "effect or implementation step is NOT necessarily another "
                "record of this concern. A record can implement one concern "
                "without implementing the entire game feature. Answer 0 if "
                "no further DISTINCT concern-specific record is needed. "
                "Never invent an extra activation to satisfy a missing "
                "output, nor an extra output to satisfy a missing activation. "
                "The host may page any necessary number of genuinely distinct "
                "source-owned records; do not apply a four-record total cap. "
                "Only count work within active_feature_scope when present. "
                "A shared source excerpt can describe multiple separately owned "
                "features; never count a neighboring feature here. The "
                "active statement scopes the work but is not original evidence."
            )},
            {"role": "user", "content": json.dumps(
                evidence, ensure_ascii=False, sort_keys=True, default=str,
            )},
        ),
        response_schema=schema,
        enable_tools=False,
        description=f"Freeze finite source-owned cardinality for {section}.{concern}.",
    )
    Draft202012Validator(schema).validate(answer)
    return validate_source_record_total(
        source_request, int(answer["additional_records"]),
        existing_count=len(first_rows))


def _reconcile_duplicate_concern_continuation(
    router: Any,
    prompt: str,
    *,
    section: str,
    concern: str,
    accepted: Sequence[Mapping[str, Any]],
    rejected: Sequence[Mapping[str, Any]],
    remaining: int,
    original_source_text: str | None = None,
    feature: Mapping[str, Any] | None = None,
    section_context: Mapping[str, Any] | None = None,
    on_additional_call: Any = None,
) -> dict[str, str] | None:
    """Adjudicate a duplicate against the *named concern*, not all gameplay.

    A model-counted continuation is not an executable obligation. Missing
    outcomes in other concerns cannot force another activation record.
    Independently authored feature paraphrases cannot cite themselves as
    original user evidence.
    """
    from .fixed_template_generation import generate_fixed_template_value
    from .task_template_catalog import load_record_template

    # A focused planner prompt embeds model-authored summaries. Only the
    # original user source span is an admissible quote authority.
    source = str(original_source_text or prompt).strip()
    if not source:
        raise ValueError("AUTHORED_STRUCTURED_DESIGN_SOURCE_REQUIRED")

    from .token_budgeted_text import token_budgeted_text

    concern_template = load_record_template(f"feature/{section}/{concern}")
    schema = {
        "type": "object",
        "properties": {
            "gap_status": {
                "type": "string",
                "enum": [
                    "covered",
                    "missing_current_concern",
                    "missing_other_concern",
                ],
            },
            "source_quote": token_budgeted_text({"type": "string"}),
            "missing_action": token_budgeted_text({"type": "string"}),
        },
        "required": ["gap_status", "source_quote", "missing_action"],
        "additionalProperties": False,
    }
    # A rejected page and the model-generated feature summary are not source
    # evidence. Including either teaches a weaker model to quote its own
    # English paraphrase rather than the user's original Korean/other text.
    # The frozen additional-total estimate is not evidence either.
    evidence = {
        "original_user_source": source,
        "section": section,
        "concern": concern,
        "concern_record_fields": DETAIL_RECORDS[section][concern].split(),
        "concern_task": concern_template.get("task", ""),
        "concern_rules": concern_template.get("rules", ()),
        "accepted_records": list(accepted),
    }
    scope_context = _feature_scope_context(feature)
    if scope_context:
        evidence["active_feature_scope"] = scope_context
    if section_context:
        evidence["other_accepted_concerns"] = dict(section_context)
    decision = generate_fixed_template_value(
        router,
        "planner",
        (
            {"role": "system", "content": (
                "Audit ONLY whether another distinct record is required in "
                "the NAMED worksheet concern. Its task, field names, and "
                "existing accepted records define what that concern represents. "
                "The original USER SOURCE, not any model-authored active feature "
                "summary or guessed additional count, is the sole authority "
                "for a missing obligation. 'covered': no separate record in "
                "the named concern is required. 'missing_other_concern': "
                "a different kind of behavior/result is needed but must be "
                "authored under another concern; it is NOT a missing row in "
                "this concern. 'missing_current_concern': the source requires "
                "a distinct additional record with the NAMED concern's fields, "
                "not just an unimplemented downstream outcome. For this last "
                "case quote a contiguous exact string from original_user_source "
                "and describe the separate concern-specific record; for "
                "covered/missing_other_concern return empty strings for "
                "source_quote and missing_action. Do not infer an additional "
                "record merely because the accepted record does not implement "
                "the entire game feature. When active_feature_scope is present, "
                "audit ONLY that feature. The original source may be shared with "
                "neighboring features; their missing behavior belongs elsewhere. "
                "The active statement is a scope selector, never quote evidence. "
                "Do not invent optional variations of a covered event or split one "
                "parameterized action into multiple equivalent rows. A read-only "
                "query is not a state mutation."
            )},
            {"role": "user", "content": json.dumps(
                evidence, ensure_ascii=False, sort_keys=True, default=str,
            )},
        ),
        response_schema=schema,
        enable_tools=False,
        description=f"Constrain continuation scope for {section}.{concern}.",
    )
    Draft202012Validator(schema).validate(decision)
    status = decision["gap_status"]
    source_quote = decision["source_quote"].strip()
    missing_action = decision["missing_action"].strip()
    if status != "missing_current_concern":
        # A model can fill descriptive fields despite choosing an explicit
        # no-new-current-concern status. Those extra strings have no authority
        # to manufacture work; reject them without treating noisy prose as
        # an engine-level exception or semantic forward progress.
        if source_quote or missing_action:
            print(
                "AUTHORED_STRUCTURED_DESIGN_NONCURRENT_GAP_IGNORED: "
                f"{section}.{concern} status={status}",
                flush=True,
            )
        return None
    from .source_quote_contract import _source_quote_bounds
    if (
        not source_quote or not missing_action
        or _source_quote_bounds(source, source_quote) is None
    ):
        # A model-guessed extra count and an English paraphrase do not
        # establish a user-owned obligation. Once repeated rows show no
        # progress, an unsupported *positive* audit cannot force additional
        # invented work or turn a bounded estimate into a fatal error.
        # Required state action minimums are separately guarded by the
        # caller and still fail closed on missing executable actions.
        print(
            "AUTHORED_STRUCTURED_DESIGN_UNPROVEN_CONTINUATION_REJECTED: "
            f"{section}.{concern} no verbatim user-source support for "
            "the model-estimated additional record",
            flush=True,
        )
        return None
    if scope_context:
        # A verbatim quote alone proves provenance, not feature ownership.
        # A second, narrowly scoped decision must approve a positive receipt.
        if on_additional_call is not None:
            on_additional_call()
        ownership_schema = {
            "type": "object", "properties": {
                "ownership": {"type": "string", "enum": [
                    "active_feature_missing_record", "outside_or_already_covered"]},
            }, "required": ["ownership"], "additionalProperties": False,
        }
        ownership = generate_fixed_template_value(
            router, "planner", (
                {"role": "system", "content": (
                    "Independently check ownership of this proposed extra record. "
                    "The active feature statement is the exclusive work boundary; "
                    "the original quote may include other independent user actions. "
                    "Approve ONLY when this precise proposed action belongs to the "
                    "active feature, is supported by the quote, is a separate record "
                    "of the named concern, and is not already covered. Do not approve "
                    "a neighboring feature, downstream consumer, optional mechanic, "
                    "or an implementation detail of an existing record. If uncertain, "
                    "choose outside_or_already_covered."
                )},
                {"role": "user", "content": json.dumps({
                    "active_feature": scope_context["active_statement"],
                    "original_quote": source_quote,
                    "proposed_action": missing_action,
                    "section": section, "concern": concern,
                    "accepted_records": list(accepted),
                }, ensure_ascii=False, sort_keys=True, default=str)},
            ), response_schema=ownership_schema, enable_tools=False,
            description=f"Verify independent feature ownership of {section}.{concern} gap.",
        )
        Draft202012Validator(ownership_schema).validate(ownership)
        if ownership["ownership"] != "active_feature_missing_record":
            print(f"AUTHORED_STRUCTURED_DESIGN_OUTSIDE_FEATURE_GAP_REJECTED: {section}.{concern}",
                  flush=True)
            return None
    return {"source_quote": source_quote, "missing_action": missing_action}


def _generate_section_record_counts(
    router: Any,
    prompt: str,
    *,
    section: str,
    completed: Mapping[str, Mapping[str, Any]],
) -> dict[str, int]:
    """Decide relevant concerns once, before spending calls on their fields."""
    from .fixed_template_generation import generate_fixed_template_value
    from .planning_section_dependencies import SECTION_DEPENDENCIES

    concerns = DETAIL_RECORDS[section]
    required = frozenset(_CORE_REQUIRED_CONCERNS.get(section, ()))
    # Constrain the count *before* inference: a short small-model response must
    # never erase the actual behavior while aggressively pruning optional work.
    # Source-neutral planning has only requirement/design records, not
    # externally verified platform symbols. Derive evidence-only concerns
    # from the canonical record catalog rather than a hard-coded mod feature.
    from .task_template_catalog import evidence_bound_worksheet_concerns, load_record_template
    evidence_bound = evidence_bound_worksheet_concerns(section, concerns)
    concern_contracts = {
        name: {"fields": fields,
               "task": template.get("task", ""),
               "rules": template.get("rules", ())}
        for name, fields in concerns.items()
        for template in (load_record_template(f"feature/{section}/{name}"),)
    }
    schema = {
        "type": "object",
        "properties": {name: {"type": "string", "enum": (
            ["0"] if name in evidence_bound else [
                str(n) for n in range(1 if name in required else 0,
                                       PLANNER_CONCERN_MAX_RECORDS + 1)
            ]
        )} for name in concerns},
        "required": list(concerns),
        "additionalProperties": False,
    }
    prerequisites = {name: completed[name] for name in SECTION_DEPENDENCIES.get(section, ())
                     if name in completed}
    value = generate_fixed_template_value(router, "planner", (
        {"role": "system", "content": (
            "Select FIRST TRANSPORT PAGE record counts for the USER-REQUESTED "
            "feature, not a permanent total or maximum. Each positive count "
            "is at most the page capacity; the host will request further pages "
            "until no source-required concern records remain. Preserve its "
            "actor, activation, observable outcome and successful result. "
            "A count of zero means genuinely irrelevant, not a way to skip "
            "gameplay. Use the maximum page size when further distinct records "
            "are required. Never invent features merely to fill a page. "
            "Honor the schema's nonzero core fields."
        )},
        {"role": "user", "content": prompt + f"\n\nSection: {section}\nConcern fields:\n"
         + json.dumps(concern_contracts, ensure_ascii=False)
         + "\nCanonical prerequisite design:\n"
         + json.dumps(prerequisites, ensure_ascii=False, separators=(",", ":"))},
    ), response_schema=schema, enable_tools=False,
       description=f"Select relevant {section} concerns before field authoring.",
       )
    counts = {name: int(value[name]) for name in concerns}
    # Preserve the schema invariant even when a provider ignores its JSON enum:
    # the next page must author the missing record, not silently omit gameplay.
    for name in required:
        counts[name] = max(1, counts[name])
    for name in evidence_bound:
        counts[name] = 0
    return counts

@dataclass(frozen=True)
class _PlannerPageRequest:
    section: str
    chunk_index: int
    chunk_count: int
    concerns: Sequence[str]
    completed: Mapping[str, Mapping[str, Any]]
    media_paths: Sequence[str | Path]
    fixed_state_trigger: str | None = None


@dataclass(frozen=True)
class _PlannerSectionRequest:
    router: Any
    prompt: str
    section: str
    completed: Mapping[str, Mapping[str, Any]]
    media_paths: Sequence[str | Path]
    chunks: Sequence[Sequence[str]]
    slots: int
    budget: Any = None
    record_counts: Mapping[str, int] | None = None
    shared_state_variables: Sequence[Mapping[str, Any]] = ()
    fixed_state_trigger: str | None = None
    minimum_action_count: int = 0
    checkpoint: Any = None
    feature: Mapping[str, Any] | None = None


_UNAUTHORED_TEXT = frozenset({
    "n/a", "na", "none", "not applicable", "not-applicable", "todo", "tbd",
    "unknown", "same as above", "same-as-above",
})
# The decoder may represent an explicit absence as a string. Only a field
# whose canonical schema admits JSON null may use that absence; this is never
# a license to invent a default for a nonnullable gameplay value.
_EXPLICIT_NULL_SPELLINGS = frozenset({"none", "null", "no default", "no prerequisite"})


def _field_allows_null(schema: Mapping[str, Any]) -> bool:
    raw = schema.get("type")
    return raw == "null" or (
        isinstance(raw, (list, tuple)) and "null" in raw
    )


def _normalize_authored_nullable_absence(
    value: Any, schema: Mapping[str, Any],
) -> Any:
    """Normalize explicit model 'none' only when the field contract admits null.

    Do not synthesize a missing property, convert arbitrary placeholders,
    or rewrite any non-nullable gameplay field.
    """
    if not isinstance(value, Mapping):
        return value
    converted: dict[str, Any] | None = None
    for concern, concern_schema in schema.get("properties", {}).items():
        rows = value.get(concern)
        if not isinstance(rows, list):
            continue
        props = concern_schema.get("items", {}).get("properties", {})
        for index, row in enumerate(rows):
            if not isinstance(row, Mapping):
                continue
            for field, field_schema in props.items():
                if field not in row or not _field_allows_null(field_schema):
                    continue
                item = row[field]
                if (not isinstance(item, str)
                        or item.strip().casefold() not in _EXPLICIT_NULL_SPELLINGS):
                    continue
                if converted is None:
                    converted = deepcopy(value)
                converted[concern][index][field] = None
    return converted if converted is not None else value


_MODEL_PROTOCOL_TAG = re.compile(
    r"</?think(?:\s[^>]*)?>|<\|(?:im_start|im_end|assistant|system|user|"
    r"fim_prefix|fim_middle|fim_suffix|eot_id)\|>",
    flags=re.IGNORECASE,
)
_SCHEMA_FRAGMENT_ONLY = re.compile(r'^[\s\[\]{}:,;"\x27`]+$')


def _is_model_protocol_contamination(value: str) -> bool:
    """Reject control protocol artifacts inside otherwise schema-valid strings."""
    if not isinstance(value, str):
        return False
    value = value.strip()
    if not value:
        return False
    if _MODEL_PROTOCOL_TAG.search(value):
        return True
    if not _SCHEMA_FRAGMENT_ONLY.fullmatch(value):
        return False
    # A literal empty JSON object/array can itself be legitimate design data.
    # Reject punctuation fragments only when they fail JSON's own grammar.
    try:
        json.loads(value)
    except (TypeError, ValueError):
        return True
    return False


def _authored_text_problems(
    item: str,
    *,
    section: str | None,
    concern: str,
    field: str,
    row: Mapping[str, Any],
) -> tuple[str, ...]:
    problems = []
    if not item.strip() or item.strip().casefold() in _UNAUTHORED_TEXT:
        explicit_absence = False
        if section == "state_model" and concern == "variables":
            from .structured_state_runtime import (
                is_explicit_unselected_string_state_default,
                normalize_state_variable_unit,
            )
            if field == "default":
                explicit_absence = is_explicit_unselected_string_state_default(item, row)
            elif field == "unit":
                explicit_absence = normalize_state_variable_unit(item, row) == "unitless"
        if not explicit_absence:
            problems.append("unauthored")
    if _is_model_protocol_contamination(item):
        problems.append("model protocol contamination")
    if (section in DETAIL_RECORDS and concern in DETAIL_RECORDS[section]
            and field in DETAIL_RECORDS[section][concern].split()):
        from .worksheet_field_semantics import semantic_field_kind

        if (semantic_field_kind(section, concern, field) == "prose"
                and re.search(r"(.)\1{31,}", item)):
            # A decoder-valid run of one glyph is not a meaningful design.
            problems.append("degenerate prose")
    return tuple(problems)


def _unresolved_authored_page(
    value: Any,
    schema: Mapping[str, Any],
    *,
    section: str | None = None,
    section_context: Mapping[str, Any] | None = None,
) -> tuple[str, ...]:
    """Reject unauthored fields without mistaking valid state defaults for prose.

    A nullable field is still required in the model's JSON object. Distinguish
    a model-authored absence from omitted fields and non-nullable placeholders.
    """
    problems = []
    for concern, concern_schema in schema.get("properties", {}).items():
        rows = value.get(concern) if isinstance(value, Mapping) else None
        if not isinstance(rows, list):
            problems.append(f"{concern}: missing record array")
            continue
        item_schema = concern_schema.get("items", {})
        properties = item_schema.get("properties", {})
        previous_rows = (
            section_context.get(concern, ())
            if isinstance(section_context, Mapping) else ()
        )
        for index, row in enumerate(rows):
            if not isinstance(row, Mapping):
                problems.append(f"{concern}[{index}]: missing record object")
                continue
            semantic_row = row
            if (section == "state_model" and concern == "variables"
                    and isinstance(previous_rows, Sequence) and index < len(previous_rows)
                    and isinstance(previous_rows[index], Mapping)):
                semantic_row = {**row, **previous_rows[index]}
            for field in item_schema.get("required", ()):
                if field not in row:
                    problems.append(f"{concern}[{index}].{field}: missing")
                    continue
                item = row[field]
                field_schema = properties.get(field, {})
                if item is None:
                    if not _field_allows_null(field_schema):
                        problems.append(f"{concern}[{index}].{field}: unauthored")
                    continue
                if isinstance(item, str):
                    problems.extend(
                        f"{concern}[{index}].{field}: {problem}"
                        for problem in _authored_text_problems(
                            item, section=section, concern=concern,
                            field=field, row=semantic_row,
                        )
                    )
    return tuple(problems)


def _generate_authored_chunk(
    router: Any,
    prompt: str,
    *,
    page: _PlannerPageRequest,
    state_symbols: Any = None,
    section_context: Mapping[str, Any] | None = None,
    record_counts: Mapping[str, int | None] | None = None,
    on_additional_call: Any = None,
) -> dict[str, Any]:
    """Generate exactly one host-bounded concern field page."""

    from .worksheet_atomic_chunker import (
        worksheet_adaptive_semantic_page_schema,
    )

    if len(page.concerns) != 1:
        raise ValueError(
            "AUTHORED_STRUCTURED_DESIGN: planner page must contain exactly one concern"
        )
    concern = str(page.concerns[0])
    if not isinstance(record_counts, Mapping) or concern not in record_counts:
        raise ValueError(
            "AUTHORED_STRUCTURED_DESIGN: planner field page requires a host-fixed "
            f"record count for {page.section}.{concern}"
        )

    schema = worksheet_adaptive_semantic_page_schema(
        page.section,
        page.concerns,
        record_counts=record_counts,
        state_symbols=state_symbols,
    )
    # The same typed-to-canonical adapter used by the full-record author
    # must also own the field-page fallback, including count-inference pages.
    # Otherwise an invalid full record falls back to the very free-prose
    # mutation schema whose truncation caused the original failure.
    typed_mutations = (
        page.section == "algorithm" and concern == "atomic_mutations"
        and "mutations" in
        schema["properties"][concern]["items"]["properties"]
    )
    if typed_mutations:
        from .worksheet_mutation_effects import mutation_edits_schema
        from .worksheet_atomic_chunker import worksheet_chunk_schema
        from .planning_detail_slots import record_field_schema
        validation_schema = worksheet_chunk_schema(
            page.section, page.concerns,
            record_counts=record_counts, model_transport=False,
        )
        wire_schema = deepcopy(schema)
        wire_schema["properties"][concern]["items"]["properties"][
            "mutations"
        ] = mutation_edits_schema()
        from .execution_contract_policy import (
            SCHEMA_PLANNER_BUDGET_PROFILE_KEY,
            PLANNER_BUDGET_PROFILE_COMPOUND,
        )
        wire_schema[SCHEMA_PLANNER_BUDGET_PROFILE_KEY] = (
            PLANNER_BUDGET_PROFILE_COMPOUND
        )
    else:
        validation_schema = schema
        wire_schema = schema
    if (page.section == "state_model" and page.fixed_state_trigger
            and concern in {"updates", "transitions"}):
        # Make the exact event identity part of the decoder contract, not
        # a free-form string comparison that a small model can paraphrase.
        item_properties = schema["properties"][concern]["items"]["properties"]
        if "trigger" in item_properties:
            item_properties["trigger"] = {
                "type": "string",
                "enum": [page.fixed_state_trigger],
            }
    messages: Sequence[Mapping[str, Any]]
    if page.section == "state_model":
        messages = ()
    else:
        messages = _authored_chunk_messages(
            prompt,
            section=page.section,
            chunk_index=page.chunk_index,
            chunk_count=page.chunk_count,
            concerns=page.concerns,
            completed=page.completed,
            state_symbols=state_symbols,
            section_context=section_context,
            record_counts=record_counts,
        )
    if typed_mutations:
        messages = (
            {"role": "system", "content": (
                "This page authors typed state writes. The 'mutations' field "
                "must be a typed object of concrete mutable target identifiers, "
                "enumerated operations and scalar operand references. "
                "Never return a prose string, feature description or JSON "
                "serialized into that field."
            )},
            *messages,
        )
    # Recover exactly the missing bounded page rather than inventing defaults.
    # A typed write is NOT re-sampled with unconstrained prose on failure.
    attempts = 1 if typed_mutations or page.section == "state_model" else 3
    repetition_retried = False
    for attempt in range(attempts):
        try:
            value = _generate_authored_page_value(
                router,
                prompt,
                messages,
                page,
                wire_schema,
                state_symbols,
                section_context=section_context,
                on_additional_call=on_additional_call,
            )
        except Exception as exc:
            from .llama_completion_liveness_contract import is_degenerate_decode_error
            if repetition_retried or attempt + 1 >= attempts or not is_degenerate_decode_error(exc):
                raise
            repetition_retried = True
            if on_additional_call is not None:
                on_additional_call()
            messages = (*messages, {"role": "system", "content": (
                "The preceding decode repeated a fragment without finishing this page. "
                "Start the requested field values afresh, use one concise complete value "
                "per field, then close the JSON object. Preserve the requested row count."
            )})
            continue
        value = _normalize_authored_nullable_absence(value, wire_schema)
        if typed_mutations:
            from .worksheet_mutation_effects import render_mutation_edits
            from .planning_detail_slots import record_field_schema
            field_schema = record_field_schema(
                "algorithm", "atomic_mutations", "mutations"
            )
            for row in value[concern]:
                candidate = render_mutation_edits(
                    row["mutations"],
                    wire_schema["properties"][concern]["items"][
                        "properties"
                    ]["mutations"],
                    field_schema,
                )
                if candidate is None:
                    raise ValueError(
                        "AUTHORED_TYPED_MUTATION_UNRESOLVED: "
                        "reject the complete field page without accepting "
                        "a partial or invented state write"
                    )
                row["mutations"] = candidate
        from .planning_timing_provenance import invented_numeric_timing_fields

        missing = _unresolved_authored_page(
            value, validation_schema, section=page.section,
            section_context=section_context,
        )
        # A lexical timing match is not proof of an invented restriction.
        # It may be a unit conversion, a native engine interval or a design
        # detail. Report it without rejecting otherwise valid work.
        timing_notes = invented_numeric_timing_fields(
            prompt, section=page.section, concern=concern, value=value,
        )
        if timing_notes:
            print("MMM_TIMING_REVIEW_ADVISORY: " + ", ".join(timing_notes), flush=True)
        if not missing:
            return dict(value)
        if page.section == "state_model" or typed_mutations or attempt == 2:
            raise ValueError(
                "AUTHORED_STRUCTURED_PAGE_UNAUTHORED: "
                + ", ".join(missing)
                + "; this is not an accepted design."
            )
        if on_additional_call is not None:
            on_additional_call()
        messages = (
            *messages,
            {"role": "system", "content": (
                "The last response omitted required semantic fields or used placeholders: "
                + ", ".join(missing)
                + ". Reauthor this exact bounded page using the original user request "
                  "and its canonical prerequisites. Preserve host-fixed row count and "
                  "row identity; do not invent missing facts or return placeholders."
            )},
        )
    raise AssertionError("unreachable")


def _generate_authored_page_value(
    router: Any,
    prompt: str,
    messages: Sequence[Mapping[str, Any]],
    page: _PlannerPageRequest,
    schema: Mapping[str, Any],
    state_symbols: Any,
    *,
    section_context: Mapping[str, Any] | None = None,
    on_additional_call: Any = None,
) -> Any:
    from .fixed_template_generation import generate_fixed_template_value

    if (page.section == "behavior_contract"
            and page.concerns[0] == "ordering_and_timing"):
        from .planning_timing_provenance import original_request_has_timing

        row_schema = schema["properties"]["ordering_and_timing"]
        fields = tuple(row_schema["items"]["required"])
        # This column is host-required, but no cooldown mechanic is implied.
        # Avoid a model turn which can only invent a cooldown when the user
        # did not request any timing mechanic. Do not touch other fields.
        if fields == ("cooldown",) and not original_request_has_timing(prompt):
            count = row_schema.get("minItems")
            if type(count) is not int or count != row_schema.get("maxItems"):
                raise ValueError("UNSPECIFIED_COOLDOWN_REQUIRES_FIXED_ROWS")
            return {"ordering_and_timing": [{"cooldown": None} for _ in range(count)]}

    if page.section == "state_model":
        from .planner_state_authoring import (
            STATE_EXECUTABLE_FIELDS,
            author_state_field_page,
            author_state_semantic_page,
        )
        from .planning_section_dependencies import SECTION_DEPENDENCIES

        prerequisites = {name: page.completed[name]
                         for name in SECTION_DEPENDENCIES.get(page.section, ())
                         if name in page.completed}
        state_prompt = prompt + "\n\nCanonical prerequisite design for state authoring:\n" + json.dumps(
            prerequisites, ensure_ascii=False, separators=(",", ":"),
        )
        if section_context and "accepted_prior_records" in section_context:
            state_prompt += "\n\nPreviously accepted record page and host ledger cursor:\n" + json.dumps(
                {
                    key: section_context[key]
                    for key in ("accepted_prior_records", "accepted_prior_total",
                                "accepted_prior_digest", "rejected_duplicate_rows",
                                "uncovered_source_action")
                    if key in section_context
                },
                ensure_ascii=False, sort_keys=True,
            )
            state_prompt += (
                "\nAuthor only distinct NEW records for the next transport page. "
                "The full previous ledger remains host-owned. "
                "Never repeat the previously accepted records."
            )
        if section_context and section_context.get("uncovered_source_action"):
            state_prompt += (
                "\nAuthor ONLY the source-reviewed missing action above. "
                "Bind each projected field to that same action, preserve the "
                "typed state ABI, and never invent another feature or a write "
                "for a read-only query."
            )

        concern = str(page.concerns[0])
        concern_schema = schema["properties"][concern]
        fields = tuple(concern_schema["items"]["required"])

        executable = [
            field for field in fields
            if field in STATE_EXECUTABLE_FIELDS
        ]

        if executable:
            if len(fields) != 1 or len(executable) != 1:
                raise ValueError(
                    "STATE_EXECUTABLE_PAGE_MUST_BE_SINGLETON: "
                    f"{concern}: {fields!r}"
                )

            existing_rows: Sequence[Mapping[str, Any]] = ()
            if isinstance(section_context, Mapping):
                candidate_rows = section_context.get(concern)
                if isinstance(candidate_rows, Sequence) and not isinstance(
                    candidate_rows, (str, bytes, bytearray)
                ):
                    existing_rows = tuple(
                        row for row in candidate_rows if isinstance(row, Mapping)
                    )
            return author_state_field_page(
                router,
                state_prompt,
                concern=concern,
                field=executable[0],
                count=concern_schema["minItems"],
                symbols=state_symbols,
                existing_rows=existing_rows,
                on_additional_call=on_additional_call,
            )

        if concern_schema.get("minItems") == concern_schema.get("maxItems"):
            existing_rows: Sequence[Mapping[str, Any]] = ()
            if isinstance(section_context, Mapping):
                candidate_rows = section_context.get(concern)
                if isinstance(candidate_rows, Sequence) and not isinstance(
                    candidate_rows, (str, bytes, bytearray)
                ):
                    existing_rows = tuple(
                        row for row in candidate_rows if isinstance(row, Mapping)
                    )
            return author_state_semantic_page(
                router,
                state_prompt,
                concern=concern,
                fields=fields,
                count=int(concern_schema["minItems"]),
                item_schema=concern_schema["items"],
                existing_rows=existing_rows,
                on_additional_call=on_additional_call,
            )
    return generate_fixed_template_value(
        router,
        "planner",
        messages,
        response_schema=schema,
        media_paths=page.media_paths,
        enable_tools=False,
        description=f"Author bounded canonical {page.section} field page.",
    )


def _index_concern_pages(
    chunks: Sequence[Sequence[str]],
) -> tuple[
    list[tuple[int, Sequence[str]]],
    dict[str, list[tuple[int, Sequence[str]]]],
    list[str],
]:
    indexed = list(enumerate(chunks, start=1))
    pages: dict[str, list[tuple[int, Sequence[str]]]] = {}
    order: list[str] = []
    for index, page in indexed:
        if len(page) != 1:
            raise ValueError(
                "AUTHORED_STRUCTURED_DESIGN: host planner page contains multiple concerns"
            )
        concern = str(page[0])
        if concern not in pages:
            pages[concern] = []
            order.append(concern)
        pages[concern].append((index, page))
    return indexed, pages, order


def _merge_page_rows(
    current: list[dict[str, Any]],
    rows: Any,
) -> list[dict[str, Any]]:
    if not isinstance(rows, list):
        return current
    while len(current) < len(rows):
        current.append({})
    for row_index, row in enumerate(rows):
        if isinstance(row, Mapping):
            current[row_index].update(deepcopy(dict(row)))
    return current


def _concern_record_identity(
    section: str, concern: str, record: Mapping[str, Any],
) -> str:
    """Use canonical host identity where it exists, not prose equality.

    State variables are uniquely addressable by name. Two pages assigning
    different types/defaults to the same symbol are a collision even when
    their full JSON records differ. Other concerns can legitimately contain
    multiple rules with the same trigger or kind, so use exact whole-record
    identity instead of guessing a generic field is unique.
    """
    if section == "state_model" and concern == "variables":
        name = str(record.get("name") or "").strip()
        if not name:
            raise ValueError(
                "AUTHORED_STRUCTURED_STATE_VARIABLE_ID_REQUIRED"
            )
        return "state-variable:" + name
    return json.dumps(
        record, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"),
    )


def _concern_batch_cache_input(
    request: _PlannerSectionRequest,
    concern: str,
    pages: Sequence[tuple[int, Sequence[str]]],
    *,
    count: int,
    base_context: Mapping[str, Any] | None,
    prior_digest: str,
    state_symbols: Any,
) -> dict[str, Any]:
    return {
        "prompt": request.prompt,
        "completed": request.completed,
        "section": request.section,
        "concern": concern,
        "projections": [
            {
                "index": index,
                "fields": dict(getattr(page, "field_projection", {})),
            }
            for index, page in pages
        ],
        "count": count,
        "semantic_contract_revision": "source_gap_receipts_v16",
        "base_context": base_context,
        "prior_digest": prior_digest,
        "state_symbols": (
            state_symbols.prompt_text()
            if hasattr(state_symbols, "prompt_text")
            else str(state_symbols) if state_symbols is not None else ""
        ),
        "fixed_state_trigger": request.fixed_state_trigger,
        "required_source_actions": request.minimum_action_count,
    }


def _load_accepted_concern_batch(
    request: _PlannerSectionRequest,
    concern: str,
    pages: Sequence[tuple[int, Sequence[str]]],
    *,
    stage: str,
    inputs: Mapping[str, Any],
    expected_count: int,
) -> list[tuple[int, dict[str, Any]]] | None:
    if request.checkpoint is None or request.feature is None:
        return None
    cached = request.checkpoint.load_request_design_stage(
        request.feature, request.shared_state_variables,
        stage, inputs,
    )
    if not isinstance(cached, list) or len(cached) != len(pages):
        return None
    from .worksheet_atomic_chunker import worksheet_chunk_schema
    result = []
    state_rows: list[dict[str, Any]] = []
    for entry, (index, projection) in zip(cached, pages, strict=True):
        if not isinstance(entry, Mapping) or entry.get("index") != index:
            return None
        value = entry.get("value")
        if not isinstance(value, Mapping):
            return None
        schema = worksheet_chunk_schema(
            request.section, projection,
            record_counts={concern: expected_count},
            # Preserve typed state ABI while accepting the original wider
            # canonical semantic prose on completed non-state records.
            model_transport=(request.section == "state_model"),
        )
        if next(Draft202012Validator(schema).iter_errors(value), None) is not None:
            return None
        # An old checkpoint may contain JSON-valid model control text that
        # escaped the prior shape-only gate. Reject only that tainted batch,
        # retaining other previously accepted concern stages.
        section_context = None
        if request.section == "state_model" and concern == "variables":
            # A default projection relies on the type saved on an earlier page.
            _merge_page_rows(state_rows, value[concern])
            section_context = {concern: state_rows}
        if _unresolved_authored_page(
            value, schema, section=request.section, section_context=section_context,
        ):
            return None
        result.append((index, deepcopy(dict(value))))
    return result


def _save_accepted_concern_batch(
    request: _PlannerSectionRequest,
    *,
    stage: str,
    inputs: Mapping[str, Any],
    pages: Sequence[tuple[int, Mapping[str, Any]]],
) -> None:
    if request.checkpoint is None or request.feature is None:
        return
    request.checkpoint.save_request_design_stage(
        request.feature, request.shared_state_variables, stage, inputs,
        [
            {"index": index, "value": deepcopy(dict(value))}
            for index, value in pages
        ],
    )


def _generate_source_gap_targeted_page(
    router: Any,
    prompt: str,
    *,
    page: _PlannerPageRequest,
    record_counts: Mapping[str, int],
    section_context: Mapping[str, Any],
    state_symbols: Any = None,
) -> dict[str, Any]:
    """Use an independent, source-specific authoring request after repetition.

    The ordinary authoring prompt can be a fixed point for a small model, even
    when told three times not to repeat its last page. A semantic gap reviewer
    can identify a different action. Give that action its own bounded JSON
    authoring call without the previous worksheet prompt or rejected
    completion as a completion example. The host still validates the
    canonical page and its duplicate identities before accepting anything.
    """
    from .fixed_template_generation import generate_fixed_template_value
    from .worksheet_atomic_chunker import worksheet_adaptive_semantic_page_schema
    from .task_template_catalog import load_record_template
    from .planning_timing_provenance import invented_numeric_timing_fields

    concern = str(page.concerns[0])
    gap = section_context.get("uncovered_source_action")
    if not isinstance(gap, Mapping) or not str(gap.get("missing_action", "")).strip():
        raise ValueError("AUTHORED_STRUCTURED_GAP_ACTION_REQUIRED")
    schema = worksheet_adaptive_semantic_page_schema(
        page.section, page.concerns, record_counts=record_counts,
        state_symbols=state_symbols,
    )
    evidence = {
        "original_feature_request": prompt,
        "source_quote": gap["source_quote"],
        "required_missing_behavior": gap["missing_action"],
        "active_section": page.section,
        "active_concern": concern,
        "fields_to_author": list(page.concerns.field_projection[concern]),
        "record_count": record_counts[concern],
        "concern_contract": {
            "task": load_record_template(
                f"feature/{page.section}/{concern}"
            ).get("task", ""),
        },
        "already_accepted_canonical_records": (
            section_context.get("accepted_prior_records", {}).get(concern, ())
        ),
        "partial_rows_for_this_new_page": section_context.get(concern, ()),
    }
    value = generate_fixed_template_value(
        router, "planner", (
            {"role": "system", "content": (
                "Author the indicated MISSING source-required behavior as a NEW "
                "canonical record of the specified concern, with exactly the "
                "specified fields and row count. Work from the specific "
                "missing behavior, NOT a prior model output. For a trigger or "
                "entry condition, specify the event that INITIATES the missing "
                "behavior, not the behavior's result; for an output or state "
                "change, specify the actual result. A candidate activation "
                "must be required by the active feature, not by a convenient "
                "but independent auxiliary interaction. "
                "Never copy previously accepted records, never fabricate "
                "neighboring features, and preserve the identities and order "
                "of any partial rows for this NEW page. No placeholders."
            )},
            {"role": "user", "content": json.dumps(
                evidence, ensure_ascii=False, sort_keys=True, default=str,
            )},
        ),
        response_schema=schema,
        media_paths=(),
        enable_tools=False,
        description=(
            f"Source-specific canonical gap repair for {page.section}.{concern}."
        ),
    )
    value = _normalize_authored_nullable_absence(value, schema)
    Draft202012Validator(schema).validate(value)
    missing = _unresolved_authored_page(
        value, schema, section=page.section, section_context=section_context,
    )
    timing_notes = invented_numeric_timing_fields(
        prompt, section=page.section, concern=concern, value=value,
    )
    if timing_notes:
        print("MMM_TIMING_REVIEW_ADVISORY: " + ", ".join(timing_notes), flush=True)
    if missing:
        raise ValueError(
            "AUTHORED_STRUCTURED_GAP_PAGE_UNAUTHORED: " + ", ".join(missing)
        )
    return deepcopy(dict(value))


def _feature_original_source_text(
    feature: Mapping[str, Any] | None,
) -> str | None:
    """Return the verbatim source span, never a model-authored feature summary.

    The source span is host-owned in request_scope. A malformed optional
    feature fixture must not turn a paraphrase into original user evidence.
    """
    if not isinstance(feature, Mapping):
        return None
    span = feature.get("source_span")
    if not isinstance(span, Mapping):
        return None
    value = span.get("text")
    if not isinstance(value, str):
        return None
    return value.strip() or None


def _generate_concern_pages(
    request: _PlannerSectionRequest,
    concern: str,
    pages: Sequence[tuple[int, Sequence[str]]],
    *,
    state_symbols: Any = None,
    base_context: Mapping[str, Any] | None = None,
    initial_only: bool = False,
    initial_override: tuple[list[dict[str, Any]], list[tuple[int, dict[str, Any]]]] | None = None,
    additional_total_override: int | None = None,
) -> tuple[list[dict[str, Any]], list[tuple[int, dict[str, Any]]]]:
    if not pages:
        return [], []

    authored_rows: list[dict[str, Any]] = []
    results: list[tuple[int, dict[str, Any]]] = []
    fixed_count: int | None = (
        request.record_counts.get(concern)
        if request.record_counts is not None else None
    )
    if fixed_count == 0:
        return [], [(idx, {concern: []}) for idx, _page in pages]

    if request.section == "state_model" and fixed_count is None:
        if request.budget is not None:
            request.budget.consume("structured.state_model.cardinality")
        fixed_count = _generate_concern_record_count(
            request.router,
            request.prompt,
            section=request.section,
            concern=concern,
            completed=request.completed,
            state_symbols=state_symbols,
            section_context=base_context,
        )
        if fixed_count == 0:
            return [], [(idx, {concern: []}) for idx, _page in pages]

    initial_stage = request.section + "::" + concern + "::batch:0"
    initial_inputs = _concern_batch_cache_input(
        request, concern, pages, count=fixed_count,
        base_context=base_context, prior_digest="", state_symbols=state_symbols,
    )
    saved_initial = (
        _load_accepted_concern_batch(
            request, concern, pages, stage=initial_stage,
            inputs=initial_inputs, expected_count=fixed_count,
        ) if type(fixed_count) is int else None
    )
    if initial_override is not None:
        authored_rows, results = deepcopy(initial_override)
        # A second phase reuses the accepted first batch, not another model
        # generation. Cardinality is now fixed by those exact accepted rows.
        fixed_count = len(authored_rows)
        saved_initial = results
    if saved_initial is not None:
        results = saved_initial
        for _, value in results:
            authored_rows = _merge_page_rows(authored_rows, value[concern])
    else:
        from .worksheet_concern_batch_author import try_author_full_concern_rows

        full_results = try_author_full_concern_rows(
            request, concern, pages, record_count=fixed_count,
            context=base_context,
        )
        if full_results is not None:
            results = full_results
            for _, value in results:
                authored_rows = _merge_page_rows(
                    authored_rows, value[concern])
        else:
            for i, (index, concerns) in enumerate(pages):
                context = deepcopy(dict(base_context or {}))
                if authored_rows:
                    context[concern] = deepcopy(authored_rows)
                page = _PlannerPageRequest(
                    section=request.section,
                    chunk_index=index,
                    chunk_count=len(request.chunks),
                    concerns=concerns,
                    completed=request.completed,
                    media_paths=request.media_paths,
                    fixed_state_trigger=request.fixed_state_trigger,
                )
                if request.budget is not None:
                    call_count = 1
                    if request.section == "state_model" and fixed_count is not None:
                        # Every state page now emits exactly one model call per host-fixed
                        # row, regardless of how many semantic fields the page projects.
                        call_count = max(1, int(fixed_count))
                    request.budget.consume(
                        f"structured.{request.section}.page",
                        count=call_count,
                    )
                value = _generate_authored_chunk(
                    request.router,
                    request.prompt,
                    page=page,
                    state_symbols=state_symbols,
                    section_context=context or None,
                    record_counts={concern: fixed_count},
                    on_additional_call=(
                        (lambda: request.budget.consume(
                            f"structured.{request.section}.page_recovery"))
                        if request.budget is not None else None
                    ),
                )
                rows = value.get(concern, [])
                if not isinstance(rows, list):
                    raise ValueError(
                        f"AUTHORED_STRUCTURED_DESIGN: {request.section}.{concern} page "
                        f"{index} must return a record array"
                    )
                if request.section != "state_model" and i == 0 and fixed_count is None:
                    fixed_count = len(rows)
                    if fixed_count == 0:
                        return [], [(idx, {concern: []}) for idx, _page in pages]
                elif fixed_count is not None and len(rows) != fixed_count:
                    raise ValueError(
                        f"AUTHORED_STRUCTURED_DESIGN_CARDINALITY_DRIFT: "
                        f"{request.section}.{concern} expected {fixed_count} rows, "
                        f"got {len(rows)}"
                    )
                authored_rows = _merge_page_rows(authored_rows, rows)
                results.append((index, value))
    # The accepted response already passed its closed schema. Do not turn
    # English sentence endings, identifier lengths or semantic restatements
    # into another inference gate. Executable IR is validated by its owner.
    # Only fully assembled rows have identities. A single repeated field
    # (such as a common source-evidence ID) is NOT an identity collision.
    # A model-selected cardinality is not proof that identical complete rows
    # represent different requested behaviors. Compact exact duplicates
    # across *all* field pages in lockstep, leaving distinct rows untouched.
    # Preserve the original transport batch in the checkpoint so its schema
    # still matches the host-requested cardinality on restart.
    raw_initial_results = results
    if request.section == "state_model" and concern == "variables":
        # State variables have stronger symbol-name identity. A repeated name
        # may hide incompatible type/default declarations and must not collapse.
        initial_ids = [
            _concern_record_identity(request.section, concern, row)
            for row in authored_rows
        ]
        if len(set(initial_ids)) != len(initial_ids):
            raise ValueError(
                "AUTHORED_STRUCTURED_STATE_VARIABLE_ID_COLLISION: "
                "duplicate state symbol in a first authoring batch"
            )
    else:
        authored_rows, results, collapsed = compact_identical_completed_rows(
            concern, authored_rows, results,
            required_fields=DETAIL_RECORDS[request.section][concern].split(),
        )
        if collapsed:
            print(
                f"AUTHORED_STRUCTURED_DESIGN_EXACT_DUPLICATES_COMPACTED: "
                f"{request.section}.{concern} removed={collapsed}",
                flush=True,
            )
    if (type(fixed_count) is int and fixed_count > 0
            and (saved_initial is None or raw_initial_results != saved_initial)):
        # A restored incomplete text field cannot pass source validation
        # without the host publishing the entire repaired batch.
        _save_accepted_concern_batch(
            request, stage=initial_stage, inputs=initial_inputs,
            pages=raw_initial_results,
        )
    if initial_only:
        return authored_rows, results
    # The first fixed count is one transport page, not the semantic total.
    # Continue on a zero-cardinality signal, with every page admitted to the
    # complete host ledger. Do not send all prior rows back on every call:
    # they are kept in canonical host state and individually deduplicated;
    # model pages only receive the latest rows, absolute cursor and digest.
    # The original full source request remains in every planner call.
    if fixed_count and (
        not request.fixed_state_trigger or concern not in {"updates", "transitions"}
    ):
        import hashlib

        accepted = deepcopy(authored_rows)
        accepted_keys = {
            _concern_record_identity(request.section, concern, row)
            for row in accepted
        }
        if len(accepted_keys) != len(accepted):
            raise ValueError(
                "AUTHORED_STRUCTURED_DESIGN_CONTINUATION_NO_PROGRESS: "
                f"{request.section}.{concern} first page contains duplicate records"
            )
        ledger_hash = hashlib.sha256()
        for row in accepted:
            identity = json.dumps(row, ensure_ascii=False, sort_keys=True)
            ledger_hash.update(identity.encode("utf-8"))
            ledger_hash.update(b"\\0")
        merged_pages = {index: deepcopy(value) for index, value in results}
        # One semantic total is checkpointed along with the exact accepted
        # first page so a restarted run does not change its remaining count.
        total_stage = request.section + "::" + concern + "::additional-total"
        total_inputs = {
            "semantic_contract_revision": "source_gap_receipts_v16",
            "prompt": request.prompt,
            "completed": request.completed,
            "first_rows": deepcopy(accepted),
            "base_context": base_context,
            "state_symbols": (
                state_symbols.prompt_text()
                if hasattr(state_symbols, "prompt_text")
                else str(state_symbols) if state_symbols is not None else ""
            ),
        }
        cached_total = (
            request.checkpoint.load_request_design_stage(
                request.feature, request.shared_state_variables,
                total_stage, total_inputs,
            )
            if request.checkpoint is not None and request.feature is not None
            else None
        )
        if additional_total_override is not None:
            if type(additional_total_override) is not int or additional_total_override < 0:
                raise ValueError("AUTHORED_STRUCTURED_BATCHED_TOTAL_INVALID")
            # A subsequent semantic gap reviewer may prove the batched
            # estimate was too large. Preserve that checked correction on
            # restart rather than replaying its known duplicate page.
            additional_total = (
                min(additional_total_override, cached_total)
                if type(cached_total) is int and cached_total >= 0
                else additional_total_override
            )
        elif type(cached_total) is int and cached_total >= 0:
            additional_total = cached_total
        else:
            if request.budget is not None:
                request.budget.consume(
                    f"structured.{request.section}.continuation_total"
                )
            additional_total = _generate_concern_additional_record_total(
                request.router, request.prompt,
                section=request.section,
                concern=concern,
                completed=request.completed,
                first_rows=accepted,
                state_symbols=state_symbols,
                section_context=base_context,
                original_source_text=_feature_original_source_text(
                    request.feature
                ),
                feature=request.feature,
            )
            if request.checkpoint is not None and request.feature is not None:
                request.checkpoint.save_request_design_stage(
                    request.feature, request.shared_state_variables,
                    total_stage, total_inputs, additional_total,
                )
        if request.section == "state_model" and concern == "updates":
            prior_transitions = len((base_context or {}).get("transitions", ()))
            additional_total = max(
                additional_total,
                request.minimum_action_count
                - prior_transitions - len(accepted),
            )
        # Count admission checks only the type and source presence, not a
        # guessed semantic limit. Transport capacity applies to each page.
        if additional_total_override is None:
            from .source_cardinality_authority import validate_source_record_total
            validate_source_record_total(
                _feature_original_source_text(request.feature) or request.prompt,
                additional_total, existing_count=len(accepted),
            )
        remaining = additional_total
        # A model count is an estimate, not authority to schedule arbitrary
        # work. Real source-owned features and oversized legacy estimates
        # require a new source-supported missing-action receipt for EACH row.
        # Never silently clamp a legitimate large source requirement.
        reviewed = additional_total > 0 and (
            bool(_feature_scope_context(request.feature))
            or additional_total > _CONTINUATION_UNREVIEWED_WINDOW
        )
        reviewed_gaps: set[tuple[str, str]] = set()
        review_steps = 0
        if reviewed:
            print(
                "AUTHORED_STRUCTURED_DESIGN_SOURCE_GAP_MODE: "
                f"{request.section}.{concern} estimate={additional_total}",
                flush=True,
            )
        batch_capacity = 1 if reviewed else min(remaining, PLANNER_CONCERN_MAX_RECORDS)
        # First-page projections were proven at the initial count. Prove them
        # again at a common continuation count so all columns can merge by row.
        # State pages already make a separate bounded model call for each row.
        if batch_capacity and request.section != "state_model":
            from .worksheet_atomic_chunker import worksheet_concern_batch_capacity

            batch_capacity = worksheet_concern_batch_capacity(
                request.section, concern, [projection for _, projection in pages],
                max_count=batch_capacity,
            )
        while remaining > 0 or reviewed:
            next_count = 1 if reviewed else min(remaining, batch_capacity)
            recent = accepted[-PLANNER_CONCERN_MAX_RECORDS:]
            ledger_digest = ledger_hash.hexdigest()
            continuation = {
                "accepted_prior_records": {concern: deepcopy(recent)},
                "accepted_prior_total": len(accepted),
                "accepted_prior_digest": ledger_digest,
            }
            batch_stage = (
                request.section + "::" + concern + "::batch:" + str(len(accepted))
            )
            batch_inputs = _concern_batch_cache_input(
                request, concern, pages, count=next_count,
                base_context=base_context,
                prior_digest=ledger_digest, state_symbols=state_symbols,
            )
            if reviewed:
                # The receipt is checkpointed against the accepted ledger,
                # not the model's guessed total. Restart can reuse both the
                # decision and the corresponding complete typed row.
                gap_stage = batch_stage + "::source-gap"
                gap_inputs = {**batch_inputs, "original_source": (
                    _feature_original_source_text(request.feature) or request.prompt
                ), "active_feature_scope": _feature_scope_context(request.feature)}
                cached_gap = (
                    request.checkpoint.load_request_design_stage(
                        request.feature, request.shared_state_variables,
                        gap_stage, gap_inputs,
                    ) if request.checkpoint is not None and request.feature is not None
                    else None
                )
                if isinstance(cached_gap, Mapping) and "missing" in cached_gap:
                    missing = cached_gap["missing"]
                else:
                    if review_steps >= _CONTINUATION_REVIEW_LIMIT:
                        raise ValueError(
                            "AUTHORED_STRUCTURED_DESIGN_SOURCE_REVIEW_BUDGET_EXHAUSTED: "
                            f"{request.section}.{concern}; no partial section published"
                        )
                    review_steps += 1
                    if request.budget is not None:
                        request.budget.consume(
                            f"structured.{request.section}.continuation_reconcile"
                        )
                    missing = _reconcile_duplicate_concern_continuation(
                        request.router, request.prompt, section=request.section,
                        concern=concern, accepted=accepted, rejected=(),
                        remaining=remaining, original_source_text=(
                            _feature_original_source_text(request.feature)
                        ), feature=request.feature, section_context=base_context,
                        on_additional_call=(lambda: request.budget.consume(
                            f"structured.{request.section}.gap_ownership_review"
                        )) if request.budget is not None else None,
                    )
                    if request.checkpoint is not None and request.feature is not None:
                        request.checkpoint.save_request_design_stage(
                            request.feature, request.shared_state_variables,
                            gap_stage, gap_inputs, {"missing": missing},
                        )
                minimum_pending = (
                    request.section == "state_model" and concern == "updates"
                    and len(accepted) + prior_transitions < request.minimum_action_count
                )
                if missing is None:
                    if minimum_pending:
                        raise ValueError(
                            "AUTHORED_STRUCTURED_DESIGN_CONTINUATION_NO_PROGRESS: "
                            "source review did not establish the outstanding required action"
                        )
                    break
                from .source_quote_contract import _source_quote_bounds
                if (not isinstance(missing, Mapping)
                        or not isinstance(missing.get("source_quote"), str)
                        or not isinstance(missing.get("missing_action"), str)
                        or not missing["missing_action"].strip()
                        or _source_quote_bounds(
                            gap_inputs["original_source"], missing["source_quote"]
                        ) is None):
                    raise ValueError("AUTHORED_STRUCTURED_DESIGN_SOURCE_GAP_RECEIPT_INVALID")
                gap_key = (
                    " ".join(missing["source_quote"].split()),
                    " ".join(missing["missing_action"].casefold().split()),
                )
                if gap_key in reviewed_gaps:
                    raise ValueError(
                        "AUTHORED_STRUCTURED_DESIGN_CONTINUATION_NO_PROGRESS: "
                        "source reviewer repeated an already addressed action"
                    )
                reviewed_gaps.add(gap_key)
                continuation["uncovered_source_action"] = dict(missing)
                batch_inputs["source_gap"] = dict(missing)
            saved_batch = _load_accepted_concern_batch(
                request, concern, pages, stage=batch_stage,
                inputs=batch_inputs, expected_count=next_count,
            )
            # Small models can repeat the preceding page despite an explicit
            # cursor. Reject that candidate transactionally and reauthor the
            # SAME semantic page with the collision evidence, without counting
            # the invalid rows as completed work.
            if saved_batch is not None:
                next_results = saved_batch
                next_rows: list[dict[str, Any]] = []
                for _, value in saved_batch:
                    next_rows = _merge_page_rows(next_rows, value[concern])
                new_keys = [
                    _concern_record_identity(request.section, concern, row)
                    for row in next_rows
                ]
                if (
                    len(next_rows) != next_count
                    or len(set(new_keys)) != len(new_keys)
                    or any(identity in accepted_keys for identity in new_keys)
                ):
                    raise ValueError(
                        "AUTHORED_STRUCTURED_DESIGN_STALE_BATCH_INVALID: "
                        "cached records conflict with canonical host ledger"
                    )
            else:
                semantic_complete = False
                for retry_attempt in range(3):
                    next_rows: list[dict[str, Any]] = []
                    next_results: list[tuple[int, dict[str, Any]]] = []
                    next_symbols = state_symbols
                    if request.section == "state_model" and concern == "variables":
                        from .structured_state_runtime import StateSymbolTable
                        from .state_definition_merge import merge_state_definitions
                        next_symbols = StateSymbolTable(
                            merge_state_definitions(
                                request.shared_state_variables, accepted,
                            )
                        )

                    from .worksheet_concern_batch_author import (
                        try_author_full_concern_rows,
                    )
                    # At the last source-gap retry, preserve the explicit
                    # uncovered-source repair rather than a generic whole row.
                    complete_results = (
                        None if (reviewed or retry_attempt == 2) and
                        "uncovered_source_action" in continuation
                        else try_author_full_concern_rows(
                            request, concern, pages,
                            record_count=next_count,
                            context={
                                **deepcopy(dict(base_context or {})),
                                **deepcopy(continuation),
                            },
                        )
                    )
                    if complete_results is not None:
                        next_results = complete_results
                        for _, result in complete_results:
                            next_rows = _merge_page_rows(
                                next_rows, result[concern])
                    else:
                        for index, concerns in pages:
                            page_context = {
                                **deepcopy(dict(base_context or {})),
                                **deepcopy(continuation),
                            }
                            if next_rows:
                                page_context[concern] = deepcopy(next_rows)
                            page = _PlannerPageRequest(
                                section=request.section,
                                chunk_index=index,
                                chunk_count=len(request.chunks),
                                concerns=concerns,
                                completed=request.completed,
                                media_paths=request.media_paths,
                                fixed_state_trigger=request.fixed_state_trigger,
                            )
                            if request.budget is not None:
                                request.budget.consume(
                                    f"structured.{request.section}.page",
                                    count=(next_count if request.section == "state_model" else 1),
                                )
                            if (
                                (reviewed or retry_attempt == 2)
                                and "uncovered_source_action" in continuation
                                and request.section != "state_model"
                            ):
                                value = _generate_source_gap_targeted_page(
                                    request.router,
                                    request.prompt,
                                    page=page,
                                    state_symbols=next_symbols,
                                    section_context=page_context,
                                    record_counts={concern: next_count},
                                )
                            else:
                                value = _generate_authored_chunk(
                                    request.router,
                                    request.prompt,
                                    page=page,
                                    state_symbols=next_symbols,
                                    section_context=page_context,
                                    record_counts={concern: next_count},
                                    on_additional_call=(
                                        (lambda: request.budget.consume(
                                            f"structured.{request.section}.page_recovery"
                                        )) if request.budget is not None else None
                                    ),
                                )
                            rows = value.get(concern)
                            if not isinstance(rows, list) or len(rows) != next_count:
                                raise ValueError(
                                    "AUTHORED_STRUCTURED_DESIGN_CONTINUATION_CARDINALITY_DRIFT: "
                                    f"{request.section}.{concern} expected {next_count} rows"
                                )
                            next_rows = _merge_page_rows(next_rows, rows)
                            next_results.append((index, dict(value)))

                    new_keys = [
                        _concern_record_identity(request.section, concern, row)
                        for row in next_rows
                    ]
                    if len(set(new_keys)) != len(new_keys) or any(
                        identity in accepted_keys for identity in new_keys
                    ):
                        if retry_attempt == 1 and not reviewed:
                            if request.budget is not None:
                                request.budget.consume(
                                    f"structured.{request.section}.continuation_reconcile"
                                )
                            missing = _reconcile_duplicate_concern_continuation(
                                request.router,
                                request.prompt,
                                section=request.section,
                                concern=concern,
                                accepted=accepted,
                                rejected=next_rows,
                                remaining=remaining,
                                original_source_text=_feature_original_source_text(
                                    request.feature
                                ),
                                feature=request.feature,
                                section_context=base_context,
                                on_additional_call=(lambda: request.budget.consume(
                                    f"structured.{request.section}.gap_ownership_review"
                                )) if request.budget is not None else None,
                            )
                            # A model-estimated total must not silently override
                            # source-owned action count invariants.
                            missing_minimum_action = (
                                request.section == "state_model"
                                and concern == "updates"
                                and len(accepted) + prior_transitions
                                < request.minimum_action_count
                            )
                            if missing is None and not missing_minimum_action:
                                semantic_complete = True
                                break
                            if missing is not None:
                                continuation["uncovered_source_action"] = missing
                        if retry_attempt == 2:
                            raise ValueError(
                                "AUTHORED_STRUCTURED_DESIGN_CONTINUATION_NO_PROGRESS: "
                                f"{request.section}.{concern} repeatedly returned "
                                "semantic duplicates despite source-coverage review; "
                                "no partial page was accepted"
                            )
                        continuation["rejected_duplicate_rows"] = deepcopy(next_rows)
                        if request.budget is not None:
                            request.budget.consume(
                                f"structured.{request.section}.continuation_repair"
                            )
                        continue
                    break
                if semantic_complete:
                    # Correct the bad frozen semantic total so checkpoint
                    # resume does not re-enter the same duplicate loop.
                    if request.checkpoint is not None and request.feature is not None:
                        request.checkpoint.save_request_design_stage(
                            request.feature, request.shared_state_variables,
                            total_stage, total_inputs,
                            len(accepted) - len(authored_rows),
                        )
                    break
                # Only a fully distinct page reaches the durable host ledger.
            if saved_batch is not None and request.section != "state_model":
                # Cached batches passed full canonical validation before
                # publication. Never infer a transport cut from their length
                # during replay; only recheck the host-owned row ledger.
                new_keys = [
                    _concern_record_identity(request.section, concern, row)
                    for row in next_rows
                ]
                if (len(set(new_keys)) != len(new_keys)
                        or any(identity in accepted_keys for identity in new_keys)):
                    raise ValueError(
                        "AUTHORED_STRUCTURED_DESIGN_RESTORED_SOURCE_COLLISION")
            accepted_keys.update(new_keys)
            for identity in new_keys:
                ledger_hash.update(identity.encode("utf-8"))
                ledger_hash.update(b"\\0")
            accepted.extend(next_rows)
            remaining = max(0, remaining - len(next_rows))
            if saved_batch is None or saved_batch != next_results:
                _save_accepted_concern_batch(
                    request, stage=batch_stage, inputs=batch_inputs,
                    pages=next_results,
                )
            for index, value in next_results:
                merged_pages[index][concern].extend(deepcopy(value[concern]))
        return accepted, [(index, merged_pages[index]) for index, _ in pages]

    return authored_rows, results


def _state_section_page_results(
    request: _PlannerSectionRequest,
    indexed: Sequence[tuple[int, Sequence[str]]],
    pages: Mapping[str, Sequence[tuple[int, Sequence[str]]]],
    order: Sequence[str],
) -> list[dict[str, Any]]:
    from .structured_state_runtime import StateSymbolTable, validate_state_concern
    from .state_definition_merge import merge_state_definitions

    ordered = list(order)
    if "variables" in ordered:
        ordered.remove("variables")
        ordered.insert(0, "variables")

    symbols = StateSymbolTable(request.shared_state_variables)
    accumulated: dict[str, Any] = {}
    by_index: dict[int, dict[str, Any]] = {}
    for concern in ordered:
        rows, results = _generate_concern_pages(
            request,
            concern,
            pages[concern],
            state_symbols=symbols,
            base_context=accumulated,
        )
        try:
            validate_state_concern(concern, rows, symbols=symbols)
        except ValueError:
            if request.checkpoint is not None and request.feature is not None:
                request.checkpoint.invalidate_request_design_stages(
                    request.feature, request.section,
                )
            raise
        if rows:
            accumulated[concern] = deepcopy(rows)
        if concern == "variables":
            symbols = StateSymbolTable(merge_state_definitions(request.shared_state_variables, rows))
        by_index.update(dict(results))
    return [by_index[index] for index, _page in indexed]


def _ordered_bounded_planning_results(
    tasks: Sequence[str],
    worker: Any,
    *,
    slots: int,
    stage: str,
) -> list[Any]:
    """One deadline-bounded scheduler for independent design concerns and waves.

    Restore the caller's stable worksheet order after completion-order execution.
    This retains parallelism without nested, unbounded executor ownership.
    """
    if slots <= 1 or len(tasks) <= 1:
        return [worker(task) for task in tasks]
    from .deadline_executor import iter_completed_with_deadlines

    completed = dict(iter_completed_with_deadlines(
        tasks, worker, max_workers=min(slots, len(tasks)), stage=stage,
    ))
    return [completed[task] for task in tasks]



def _batched_concern_additional_record_totals(
    request: _PlannerSectionRequest,
    initial: Mapping[str, tuple[list[dict[str, Any]], list[tuple[int, dict[str, Any]]]]],
    order: Sequence[str],
) -> dict[str, int]:
    """One host-owned cardinality decision per small group of concerns.

    Initial rows are already concrete and checkpointable. Independent counts
    are grouped to avoid asking a 9B model the same 'any more?' question
    dozens of times for a single feature. Every concern remains distinct and
    later continuation uses its own source/identity validator.
    """
    from .fixed_template_generation import generate_fixed_template_value
    from .planning_section_dependencies import SECTION_DEPENDENCIES
    from .task_template_catalog import load_record_template

    active = [name for name in order if initial[name][0]]
    if not active:
        return {}
    prerequisites = {
        key: request.completed[key]
        for key in SECTION_DEPENDENCIES.get(request.section, ())
        if key in request.completed
    }
    source_request = _feature_original_source_text(request.feature) or request.prompt
    from .source_cardinality_authority import (
        source_record_count_schema, validate_source_record_total,
    )
    totals: dict[str, int] = {}
    # Three short independent counts fit the same small-model decoder budget
    # without handing it a whole worksheet. No cardinality limit is imposed on
    # the feature or on any concern by the transport batch size.
    for offset in range(0, len(active), 3):
        names = active[offset:offset + 3]
        evidence = {
            "original_source": source_request,
            "section": request.section,
            "prerequisites": prerequisites,
            "concerns": [{
                "concern": name,
                "fields": DETAIL_RECORDS[request.section][name].split(),
                "task": load_record_template(
                    f"feature/{request.section}/{name}").get("task", ""),
                "rules": load_record_template(
                    f"feature/{request.section}/{name}").get("rules", ()),
                "first_page_records": deepcopy(initial[name][0]),
            } for name in names],
        }
        scope_context = _feature_scope_context(request.feature)
        if scope_context:
            evidence["active_feature_scope"] = scope_context
        schema = {
            "type": "object",
            "properties": {
                name: source_record_count_schema() for name in names
            },
            "required": names,
            "additionalProperties": False,
        }
        stage = request.section + "::batched-additional-count-v5:" + str(offset)
        saved = (
            request.checkpoint.load_request_design_stage(
                request.feature, request.shared_state_variables, stage, evidence)
            if request.checkpoint is not None and request.feature is not None
            else None
        )
        if (isinstance(saved, Mapping)
                and set(saved) == set(names)
                and all(type(saved.get(name)) is int and saved[name] >= 0
                        for name in names)):
            selected = dict(saved)
        else:
            if request.budget is not None:
                request.budget.consume(
                    f"structured.{request.section}.continuation_count_batch")
            response = generate_fixed_template_value(
                request.router, "planner", (
                    {"role": "system", "content": (
                        "For each independently named concern, count ONLY the "
                        "distinct source-required records absent from its "
                        "already accepted first page. A missing action for a "
                        "different concern does not imply another record here. "
                        "Evaluate source coverage in this same call. Return zero "
                        "when the accepted records cover the concern or any "
                        "remaining work belongs to a different concern. Count "
                        "the distinct records needed to implement the source, "
                        "not its words or the length of its text. Return one "
                        "finite count per named concern; the host pages the "
                        "chosen total and tracks row identities. Scope every count "
                        "to active_feature_scope when present: another feature "
                        "sharing the original source excerpt is not a missing "
                        "record of this feature."
                    )},
                    {"role": "user", "content": json.dumps(
                        evidence, ensure_ascii=False, sort_keys=True,
                        default=str)},
                ),
                response_schema=schema,
                enable_tools=False,
                description="Choose batched source-owned concern continuations.",
            )
            Draft202012Validator(schema).validate(response)
            selected = {name: int(response[name]) for name in names}
            # Coverage and count are decided together. Do not spend another
            # model call rechecking every positive estimate before authoring.
            # Actual duplicate/no-progress pages still use the existing
            # concern-specific reconciliation path.
            if request.checkpoint is not None and request.feature is not None:
                request.checkpoint.save_request_design_stage(
                    request.feature, request.shared_state_variables, stage,
                    evidence, selected)
        for name in names:
            validate_source_record_total(
                source_request, selected[name],
                existing_count=len(initial[name][0]))
        totals.update(selected)
    return totals


def _regular_section_page_results(
    request: _PlannerSectionRequest,
    indexed: Sequence[tuple[int, Sequence[str]]],
    pages: Mapping[str, Sequence[tuple[int, Sequence[str]]]],
    order: Sequence[str],
    *,
    allow_parallel: bool,
) -> list[dict[str, Any]]:
    # First accept all concern values as one independent wave. Only after
    # those values exist may the host evaluate whether any concern needs more.
    # This prevents one count-only model call per concern (180 on a two-feature
    # Colab production trace) without changing each concern's semantic scope.
    slots = request.slots if allow_parallel else 1

    def initial(concern: str):
        rows, results = _generate_concern_pages(
            request, concern, pages[concern], initial_only=True)
        return concern, (rows, results)

    first = dict(_ordered_bounded_planning_results(
        order, initial, slots=slots,
        stage=f"authored-section-initial-{request.section}",
    ))
    totals = _batched_concern_additional_record_totals(request, first, order)

    def continuation(concern: str):
        rows, results = first[concern]
        if not rows:
            return concern, results
        _rows, full_results = _generate_concern_pages(
            request, concern, pages[concern],
            initial_override=(rows, results),
            additional_total_override=totals[concern],
        )
        return concern, full_results

    groups = _ordered_bounded_planning_results(
        order, continuation, slots=slots,
        stage=f"authored-section-continuation-{request.section}",
    )
    by_index: dict[int, dict[str, Any]] = {}
    for _concern, results in groups:
        by_index.update(dict(results))
    return [by_index[index] for index, _page in indexed]


def _author_section(
    request: _PlannerSectionRequest,
    *,
    allow_parallel: bool,
) -> dict[str, Any]:
    from .worksheet_atomic_chunker import merge_worksheet_section_chunks

    indexed, pages, order = _index_concern_pages(request.chunks)
    if request.section == "state_model":
        results = _state_section_page_results(request, indexed, pages, order)
    else:
        results = _regular_section_page_results(
            request,
            indexed,
            pages,
            order,
            allow_parallel=allow_parallel,
        )
    try:
        return merge_worksheet_section_chunks(
            request.section, results, set(), page_specs=request.chunks,
            shared_state_variables=request.shared_state_variables,
        )
    except ValueError:
        # Every model page may be individually schema-valid while the merged
        # section violates a cross-field invariant. Replaying those stored
        # pages on the next run would reproduce the same semantic failure.
        # Invalidate this failing section only, retaining other accepted ones.
        if request.checkpoint is not None and request.feature is not None:
            request.checkpoint.invalidate_request_design_stages(
                request.feature, request.section,
            )
        raise


def author_structured_sections(
    router: Any,
    prompt: str,
    *,
    media_paths: Sequence[str | Path] = (),
    budget: Any = None,
    shared_state_variables: Sequence[Mapping[str, Any]] = (),
    checkpoint: Any = None,
    feature: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Author the canonical design as a finite host-owned dependency DAG."""

    from .model_concurrency import router_native_model_parallelism
    from .planning_section_dependencies import SECTION_DEPENDENCIES
    from .worksheet_atomic_chunker import pack_section_concerns

    slots = max(1, router_native_model_parallelism(router, role="planner"))
    # A decomposed source feature first selects its executable concern DAG.
    # Standalone/internal callers retain the existing full worksheet contract.
    # Previously all nine sections and most of their concerns ran before a
    # single source file could be generated, independent of source relevance.
    from .planning_work_graph import author_feature_work_graph
    work_graph = (
        author_feature_work_graph(
            router, prompt, feature=feature,
            shared_state_variables=shared_state_variables,
            budget=budget, checkpoint=checkpoint,
        )
        if isinstance(feature, Mapping) else None
    )
    selected = {
        section for section in WORKSHEET_SECTIONS
        if work_graph is None or any(work_graph[section].values())
    }
    completed: dict[str, Any] = {}
    pending = set(selected)
    print(
        "PLANNING_WORK_GRAPH: sections=" + str(len(selected))
        + " concerns=" + str(
            sum(sum(counts.values()) for counts in work_graph.values())
            if work_graph is not None
            else sum(map(len, DETAIL_RECORDS.values()))
        ),
        flush=True,
    )

    while pending:
        ready = [
            section
            for section in WORKSHEET_SECTIONS
            if section in pending
            and (
                set(SECTION_DEPENDENCIES.get(section, ())) & selected
            ).issubset(completed)
        ]
        if not ready:
            unresolved = {
                section: tuple(
                    dependency
                    for dependency in SECTION_DEPENDENCIES.get(section, ())
                    if dependency not in completed
                )
                for section in WORKSHEET_SECTIONS
                if section in pending
            }
            raise ValueError(
                "AUTHORED_STRUCTURED_DESIGN_DEPENDENCY_CYCLE: "
                + repr(unresolved)
            )

        snapshot = deepcopy(completed)

        def run(section: str) -> tuple[str, dict[str, Any]]:
            prerequisites = {
                dependency: deepcopy(snapshot[dependency])
                for dependency in SECTION_DEPENDENCIES.get(section, ())
                if dependency in snapshot
            }
            checkpoint_prerequisites = dict(prerequisites)
            checkpoint_prerequisites["_feature_gap_and_guard_contract"] = "v16"
            from .task_template_catalog import evidence_bound_worksheet_concerns
            if evidence_bound_worksheet_concerns(section, DETAIL_RECORDS[section]):
                checkpoint_prerequisites["_source_evidence_contract"] = (
                    "verified_bindings_only_v3"
                )
            if section == "persistence":
                # Old optional-transfer counts and accepted whole sections
                # were selected before an independent source-only review.
                # Invalidate both without discarding unrelated sections.
                checkpoint_prerequisites["_source_transfer_intent_contract"] = (
                    "source_owner_identity_only_v1"
                )
            if checkpoint is not None and feature is not None:
                cached = checkpoint.load_request_design_section(
                    feature, shared_state_variables, section,
                    checkpoint_prerequisites,
                )
                if cached is not None:
                    from .task_template_catalog import has_unevidenced_design_bindings
                    if has_unevidenced_design_bindings({section: cached}):
                        cached = None
                if cached is not None:
                    try:
                        verified = normalize_structured_sections({section: cached})
                    except ValueError:
                        pass
                    else:
                        print(
                            "REQUEST_DESIGN_SECTION_REUSED: "
                            + str(feature["requirement_id"])
                            + " " + section,
                            flush=True,
                        )
                        return section, verified[section]
            count_stage = section + "::counts"
            count_inputs = {
                "prompt": prompt,
                "prerequisites": checkpoint_prerequisites,
            }
            stored_counts = (
                checkpoint.load_request_design_stage(
                    feature, shared_state_variables, count_stage,
                    count_inputs,
                )
                if checkpoint is not None and feature is not None
                else None
            )
            required = _CORE_REQUIRED_CONCERNS.get(section, ())
            if work_graph is not None:
                # Graph-produced counts own applicability. No second 9B
                # cardinality call is needed for every section; the first
                # transport page is one row per selected concern. Additional
                # distinct rows remain source-reviewed through the existing
                # continuation ledger.
                record_counts = dict(work_graph[section])
            elif (
                isinstance(stored_counts, Mapping)
                and set(stored_counts) == set(DETAIL_RECORDS[section])
                and all(
                    type(value) is int and 0 <= value <= PLANNER_CONCERN_MAX_RECORDS
                    for value in stored_counts.values()
                )
                and all(stored_counts[name] >= 1 for name in required)
                and all(
                    stored_counts.get(name) == 0
                    for name in evidence_bound_worksheet_concerns(
                        section, DETAIL_RECORDS[section],
                    )
                )
            ):
                record_counts = dict(stored_counts)
            else:
                if budget is not None:
                    budget.consume(f"structured.{section}.cardinality")
                record_counts = _generate_section_record_counts(
                    router, prompt, section=section, completed=snapshot,
                )
                if section == "persistence":
                    # The user-authored feature source is authoritative.
                    # A worksheet cardinality guess must not create false
                    # state-copy obligations, or erase genuine requested ones.
                    from .source_transfer_intent import classify_source_transfer_intent
                    source_requirement = (
                        str(feature.get("statement") or "").strip()
                        if isinstance(feature, Mapping) else ""
                    )
                    if not source_requirement and isinstance(feature, Mapping):
                        source_requirement = str(
                            (feature.get("source_span") or {}).get("text") or ""
                        ).strip()
                    if not source_requirement:
                        source_requirement = prompt
                    source_span = (
                        feature.get("source_span")
                        if isinstance(feature, Mapping) else None
                    )
                    original_excerpt = (
                        str(source_span.get("text") or "").strip()
                        if isinstance(source_span, Mapping) else ""
                    )
                    transfer_intent = classify_source_transfer_intent(
                        router, source_requirement,
                        **({"original_source_excerpt": original_excerpt}
                           if original_excerpt else {}),
                    )
                    if transfer_intent == "not_a_state_transfer":
                        record_counts["transfers"] = 0
                    else:
                        record_counts["transfers"] = max(
                            1, record_counts.get("transfers", 0),
                        )
                if checkpoint is not None and feature is not None:
                    checkpoint.save_request_design_stage(
                        feature, shared_state_variables,
                        count_stage, count_inputs, record_counts,
                    )
            request = _PlannerSectionRequest(
                router=router,
                prompt=prompt,
                section=section,
                completed=snapshot,
                media_paths=media_paths,
                chunks=pack_section_concerns(section, record_counts=record_counts),
                slots=slots,
                budget=budget,
                record_counts=record_counts,
                shared_state_variables=shared_state_variables,
                checkpoint=checkpoint,
                feature=feature,
            )
            authored_section = _author_section(
                request,
                allow_parallel=len(ready) == 1,
            )
            if checkpoint is not None and feature is not None:
                checkpoint.save_request_design_section(
                    feature, shared_state_variables, section,
                    checkpoint_prerequisites, authored_section,
                )
            return section, authored_section

        authored = _ordered_bounded_planning_results(
            ready, run, slots=slots, stage="authored-design-wave",
        )

        authored_by_section = dict(authored)
        for section in WORKSHEET_SECTIONS:
            if section in authored_by_section:
                completed[section] = authored_by_section[section]
                pending.remove(section)

    return normalize_structured_sections(completed)


@repair_reasoning_scope()
def author_state_repair_section(
    router: Any, prompt: str, *, behavior_contract: Mapping[str, Any],
    required_action_count: int, shared_state_variables: Sequence[Mapping[str, Any]],
    budget: Any = None, media_paths: Sequence[str | Path] = (),
    fixed_state_trigger: str | None = None,
) -> dict[str, Any]:
    """Reauthor only the failing feature's state worksheet, not nine sections.

    This uses the same bounded state templates as ordinary design generation.
    The caller retains the approved UI/action ledger and all other sections.
    """
    from .model_concurrency import router_native_model_parallelism
    from .worksheet_atomic_chunker import pack_section_concerns

    if required_action_count < 1:
        raise ValueError("ACTION_REPAIR_ACTION_COUNT_REQUIRED")
    if fixed_state_trigger and required_action_count != 1:
        raise ValueError(
            "ACTION_REPAIR_FIXED_TRIGGER_REQUIRES_SINGLE_TRANSACTION: "
            "distinct source actions cannot share one executable state trigger"
        )
    completed = {"behavior_contract": deepcopy(dict(behavior_contract))}
    if budget is not None:
        budget.consume("structured.state_model.repair_cardinality")
    counts = _generate_section_record_counts(
        router, prompt, section="state_model", completed=completed,
    )
    # The caller retains all original invariants/lifecycle/cleanup records.
    # Reauthoring and discarding them consumed dozens of model decisions with
    # no effect on the accepted execution contract.
    for concern in counts:
        if concern not in {"variables", "transitions", "updates"}:
            counts[concern] = 0
    if fixed_state_trigger:
        if not 1 <= len(fixed_state_trigger) <= 128:
            raise ValueError("ACTION_REPAIR_TRIGGER_ABI_INVALID")
        # Exactly one transaction owns the command, so the model cannot
        # manufacture multiple competing updates or transitions for it.
        if counts.get("transitions", 0):
            counts["transitions"], counts["updates"] = 1, 0
        else:
            counts["updates"], counts["transitions"] = 1, 0
    elif counts.get("updates", 0) + counts.get("transitions", 0) < required_action_count:
        # Counts only ever select the NEXT fixed-size model transport page;
        # the complete action count is a host-owned completion obligation.
        counts["updates"] = max(
            counts.get("updates", 0),
            min(
                PLANNER_CONCERN_MAX_RECORDS,
                required_action_count - counts.get("transitions", 0),
            ),
        )
    request = _PlannerSectionRequest(
        router=router, prompt=prompt, section="state_model",
        completed=completed, media_paths=media_paths,
        chunks=pack_section_concerns("state_model", record_counts=counts),
        slots=max(1, router_native_model_parallelism(router, role="planner")),
        budget=budget, record_counts=counts,
        shared_state_variables=shared_state_variables,
        fixed_state_trigger=fixed_state_trigger,
        minimum_action_count=required_action_count,
    )
    result = _author_section(request, allow_parallel=True)
    spec = result["specification"]
    actual_count = len(spec.get("updates", ())) + len(spec.get("transitions", ()))
    if actual_count < required_action_count:
        raise ValueError(
            "ACTION_REPAIR_SOURCE_OPERATIONS_MISSING: "
            f"required={required_action_count} authored={actual_count}. "
            "Never accept partial source action coverage."
        )
    return {"state_model": result}


__all__ = [
    "active_concern_records",
    "author_structured_sections",
    "author_state_repair_section",
    "normalize_structured_sections",
    "render_structured_sections",
]
