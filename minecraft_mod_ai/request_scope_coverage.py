"""Review the original request against the actual meaning of approved features.

A quoted source span is provenance, not semantic coverage. Action-family
tokens (including homonyms) are only extraction hints. This pass independently
reconciles the complete original source before any worksheet or content work.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import hashlib
import json
import sqlite3

from .fixed_template_generation import _validate_native_arguments
from .request_scope import (
    _FEATURE_SCHEMA, _feature_record, _new_feature, _request_chunks, _template_rag,
)


KEY = "source_coverage_review"
_SCHEMA = "mmm/request-source-coverage-v1"


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


class RequestScopeRepairRequired(ValueError):
    """A late source gate carries its exact prepared plan for bounded repair."""

    def __init__(self, message, plan):
        super().__init__(message)
        self.plan = plan


def unresolved_feedback_key(scope):
    # Repeated source fragments must not trigger a new whole-plan attempt
    # merely because they received different behavior IDs.
    return tuple(sorted({str(row.get("source_quote") or "").strip()
                         for row in _unresolved_rows(scope)}))


def _canonical_scope(scope, prompt):
    """Legacy unanchored plans retain their existing compatibility path."""
    if not isinstance(scope, dict) or scope.get("schema_version") != "mmm/request-scope-v1":
        return False
    if scope.get("requested_prompt") != prompt:
        raise ValueError("REQUEST_SCOPE_ORIGINAL_SOURCE_MISMATCH")
    rows = scope.get("requirements")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("REQUEST_SCOPE_REQUIREMENTS_INVALID")
    if rows and all("start" not in (r.get("source_span") or {})
                    and "end" not in (r.get("source_span") or {}) for r in rows):
        return False
    ids = set()
    for row in rows:
        span = row.get("source_span") or {}
        start, end = span.get("start"), span.get("end")
        identity = row.get("requirement_id")
        if (not isinstance(identity, str) or not identity or identity in ids
                or not isinstance(row.get("statement"), str) or not row["statement"].strip()
                or type(start) is not int or type(end) is not int
                or not 0 <= start < end <= len(prompt)
                or prompt[start:end] != span.get("text")):
            raise ValueError("REQUEST_SCOPE_SOURCE_ANCHOR_INVALID: " + str(identity))
        ids.add(identity)
    return True


def _source_rows(scope):
    return [{key: row[key] for key in (
        "requirement_id", "statement", "source_span", "implementation_role")
        if key in row} | {"source_recovery": bool(row.get("source_recovery"))}
        for row in scope["requirements"]]


def _unresolved_rows(scope):
    rows = [row for row in scope.get("behavior_requirements", ())
            if row.get("source_status") == "source_preserved_unresolved"]
    return [{key: row.get(key) for key in (
        "behavior_id", "requirement_id", "source_quote", "intent", "effects")}
        for row in rows]


def _receipt(scope):
    return {"schema": _SCHEMA, "source_sha256": _digest(scope["requested_prompt"]),
            "requirements_sha256": _digest(_source_rows(scope)),
            "unresolved_sha256": _digest(_unresolved_rows(scope)),
            "status": "model_adjudicated_runtime_unverified"}


def needs_request_scope_review(scope, prompt):
    if not _canonical_scope(scope, prompt):
        return False
    return scope.get(KEY) != _receipt(scope)


def _call(router, budget, stage, payload, instructions, schema):
    if budget is not None:
        budget.consume("request_scope." + stage)
    result = router.generate_structured_data(
        "planner", [{"role": "system", "content": instructions},
                    {"role": "user", "content": json.dumps(payload, ensure_ascii=False,
                                                             separators=(",", ":"))}],
        data_name=stage, parameters=schema)
    return _validate_native_arguments(result, schema)


def _relevant_rows(scope, start, end):
    return [row for row in _source_rows(scope)
            if row["source_span"]["start"] < end and start < row["source_span"]["end"]]


def _new_identity(row):
    return (" ".join(row["statement"].split()).casefold(),
            " ".join(row["source_span"]["text"].split()).casefold())


def review_request_scope(router, prompt, scope, *, budget=None):
    """Append only independently verified missing requirements; keep old IDs.

    Every page is reviewed even if every character is already quoted. Do not
    reuse a previously terminal extraction response as coverage evidence.
    """
    if not needs_request_scope_review(scope, prompt):
        return scope
    result = deepcopy(scope)
    unresolved = _unresolved_rows(result)
    identities = {_new_identity(row) for row in result["requirements"]}
    added = []
    index = None
    index_attempted = False
    for start, chunk in _request_chunks(prompt):
        end = start + len(chunk)
        rejected = []
        # Each accepted step must introduce a distinct source-backed feature.
        # The existing extractor uses this finite source-sized search frontier.
        for _ in range(max(3, len(chunk) * 3)):
            accepted = _relevant_rows(result, start, end)
            payload = {"original_source_page": chunk, "page_start": start,
                       "approved_features": accepted,
                       "other_approved_features": [r for r in _source_rows(result)
                                                   if r not in accepted],
                       "unresolved_source_reports": unresolved,
                       "rejected_candidates": rejected}
            row = _call(router, budget, "request_scope_semantic_coverage", payload,
                "Independently compare ALL requested actions, conditions and outcomes "
                "in the original source page against the actual MEANING of the approved "
                "feature statements. A broad quote, a matching word, a resource noun, "
                "or a related prerequisite is NOT proof that an action is implemented. "
                "Do not count a planned input or result as a distinct requested operation. "
                "Return status=feature for ONE genuinely missing independently actionable "
                "user requirement, with a compact faithful statement, search_query, role "
                "and the narrowest verbatim contiguous source_quote in this page. Preserve "
                "shared constraints from the original source. Never invent a mechanic, "
                "replace an approved feature, or repeat a rejected candidate. "
                "Return status=complete with empty statement, search_query and source_quote "
                "only if every requested operation is represented and remaining words "
                "are context or constraints rather than missing independent work.",
                _FEATURE_SCHEMA)
            if row["status"] == "complete":
                if any(str(row[key]).strip() for key in ("statement", "search_query", "source_quote")):
                    raise ValueError("REQUEST_SCOPE_COVERAGE_COMPLETE_ENVELOPE_INVALID")
                break
            if not _new_feature(row, chunk, identities):
                raise ValueError("REQUEST_SCOPE_COVERAGE_NO_PROGRESS: " + str(start))
            verification_schema = {"type": "object", "properties": {
                "decision": {"type": "string", "enum": ["missing_required", "already_covered_or_unsupported"]}},
                "required": ["decision"], "additionalProperties": False}
            verification = _call(router, budget, "request_scope_missing_feature_verification",
                {**payload, "candidate": dict(row)},
                "Verify this proposed addition independently from the extraction. "
                "Approve only if the original source expressly requests this operation "
                "and none of the approved statements already implement its meaning. "
                "Do not approve an optional enhancement, paraphrase, condition alone, "
                "or a new mechanic. The quote alone is insufficient evidence.",
                verification_schema)
            if verification["decision"] != "missing_required":
                if any(item["statement"] == row["statement"] and item["source_quote"] == row["source_quote"]
                       for item in rejected):
                    raise ValueError("REQUEST_SCOPE_COVERAGE_REJECTED_REPEAT: " + str(start))
                rejected.append(dict(row))
                continue
            if not index_attempted:
                index_attempted = True
                try:
                    index = _template_rag()
                except (OSError, ValueError, RuntimeError, sqlite3.Error):
                    index = None
            record = _feature_record(prompt, start, chunk, row, index)
            identity = _new_identity(record)
            if identity in identities or any(r["requirement_id"] == record["requirement_id"]
                                             for r in result["requirements"]):
                raise ValueError("REQUEST_SCOPE_COVERAGE_DUPLICATE: " + record["requirement_id"])
            identities.add(identity)
            result["requirements"].append(record)
            added.append(record["requirement_id"])
        else:
            raise ValueError("REQUEST_SCOPE_COVERAGE_FRONTIER_EXHAUSTED: " + str(start))
    if added:
        # Old construction decisions are tied to the old requirement set.
        # Keep the immutable source and approved feature identities; regenerate
        # derived behavior/state/UI ownership only after the worksheet is merged.
        result = {key: result[key] for key in ("schema_version", "requested_prompt", "requirements")}
    result[KEY] = _receipt(result)
    print("REQUEST_SCOPE_SEMANTIC_COVERAGE: " + json.dumps(
        {"added_requirements": added, "total": len(result["requirements"]),
         "runtime_verified": False}, ensure_ascii=False), flush=True)
    return result


def new_request_features(previous, reviewed):
    old_ids = {row["requirement_id"] for row in previous.get("requirements", ())}
    return [row for row in reviewed.get("requirements", ()) if row["requirement_id"] not in old_ids]


def recover_plan_request_scope(router, plan, *, budget=None):
    """Repair old authored proposals before expensive production derivation."""
    scope = review_request_scope(router, plan.requested_prompt, plan.request_scope, budget=budget)
    if scope is plan.request_scope:
        return plan
    additions = new_request_features(plan.request_scope, scope)
    if not additions:
        return replace(plan, request_scope=scope)
    from .request_structured_design import author_request_structured_sections
    from .authored_structured_design import render_structured_sections
    from .request_scope import request_scope_context

    # Keep every existing approved worksheet row. The newly discovered
    # requirement sees the previously accepted shared state declarations.
    # Content, TypedIR and behavior jobs are derived from the expanded scope
    # and must not be reused from a different source ownership graph.
    sections = author_request_structured_sections(
        router, plan.requested_prompt, {**scope, "requirements": additions},
        media_paths=plan.media_paths, budget=budget,
        initial_sections=plan.structured_sections)
    return replace(plan, request_scope=scope, structured_sections=sections,
                   text=request_scope_context(scope).strip() + "\n\n" + render_structured_sections(sections),
                   content_design={}, typed_plan_ir={})
