"""Source-owned worksheet continuation receipts and independent admission."""
from collections.abc import Mapping, Sequence
from typing import Any
import json

from jsonschema import Draft202012Validator

from .planning_detail_slots import DETAIL_RECORDS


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


def _review_gap(router, section, concern, evidence):
    from .fixed_template_generation import generate_fixed_template_value
    from .token_budgeted_text import token_budgeted_text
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
    return decision


def _verified_quote(decision, source, section, concern):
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
    return {"source_quote": source_quote, "missing_action": missing_action}


def _approve_gap_ownership(router, *, scope_context, source_quote, missing_action,
                           section, concern, accepted, on_additional_call):
    from .fixed_template_generation import generate_fixed_template_value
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
    return ownership["ownership"] == "active_feature_missing_record"


def _reconcile_duplicate_concern_continuation(
    router: Any,
    prompt: str,
    *,
    section: str,
    concern: str,
    accepted: Sequence[Mapping[str, Any]],
    original_source_text: str | None = None,
    feature: Mapping[str, Any] | None = None,
    section_context: Mapping[str, Any] | None = None,
    on_additional_call: Any = None,
    **previous_estimate,
) -> dict[str, str] | None:
    """Adjudicate a duplicate against the *named concern*, not all gameplay.

    A model-counted continuation is not an executable obligation. Missing
    outcomes in other concerns cannot force another activation record.
    Independently authored feature paraphrases cannot cite themselves as
    original user evidence.
    """
    from .task_template_catalog import load_record_template
    # Previous transport callers may still supply rejected rows and estimates.
    # Neither is authoritative evidence of user-owned obligations.
    if set(previous_estimate) - {"rejected", "remaining"}:
        raise TypeError("unexpected continuation review input")
    source = str(original_source_text or prompt).strip()
    if not source:
        raise ValueError("AUTHORED_STRUCTURED_DESIGN_SOURCE_REQUIRED")
    concern_template = load_record_template(f"feature/{section}/{concern}")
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
    receipt = _verified_quote(
        _review_gap(router, section, concern, evidence), source, section, concern,
    )
    if receipt is None:
        return None
    if scope_context and not _approve_gap_ownership(
            router, scope_context=scope_context, section=section, concern=concern,
            accepted=accepted, on_additional_call=on_additional_call, **receipt):
        print(f"AUTHORED_STRUCTURED_DESIGN_OUTSIDE_FEATURE_GAP_REJECTED: {section}.{concern}",
              flush=True)
        return None
    return receipt
