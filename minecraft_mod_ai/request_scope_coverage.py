"""Pure source-scope coverage and repair frontier; no planner or compiler imports."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import json
from typing import Callable

from .json_stream import canonical_json_hex_digest as _digest


KEY = "source_coverage_review"
_SCHEMA = "mmm/request-source-coverage-v1"


class RequestScopeRepairRequired(ValueError):
    """A late source gate carries its exact prepared plan for bounded repair."""

    def __init__(self, message, plan):
        super().__init__(message)
        self.plan = plan


def unresolved_feedback_key(scope):
    return tuple(sorted({str(row.get("source_quote") or "").strip()
                         for row in _unresolved_rows(scope)}))


def _validate_source_anchor(row, prompt, ids):
    span = row.get("source_span") or {}
    start, end = span.get("start"), span.get("end")
    identity = row.get("requirement_id")
    if not isinstance(identity, str) or not identity or identity in ids:
        raise ValueError("REQUEST_SCOPE_SOURCE_ID_INVALID: " + str(identity))
    if not isinstance(row.get("statement"), str) or not row["statement"].strip():
        raise ValueError("REQUEST_SCOPE_STATEMENT_INVALID: " + identity)
    if (type(start) is not int or type(end) is not int
            or not 0 <= start < end <= len(prompt)):
        raise ValueError("REQUEST_SCOPE_SOURCE_ANCHOR_INVALID: " + identity)
    if prompt[start:end] != span.get("text"):
        raise ValueError("REQUEST_SCOPE_SOURCE_ANCHOR_INVALID: " + identity)
    ids.add(identity)


def _canonical_scope(scope, prompt):
    """Legacy unanchored plans retain their existing compatibility path."""
    if not isinstance(scope, dict) or scope.get("schema_version") != "mmm/request-scope-v1":
        return False
    if scope.get("requested_prompt") != prompt:
        raise ValueError("REQUEST_SCOPE_ORIGINAL_SOURCE_MISMATCH")
    rows = scope.get("requirements")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("REQUEST_SCOPE_REQUIREMENTS_INVALID")
    if rows and all(not {"start", "end"}.intersection(r.get("source_span") or {})
                    for r in rows):
        return False
    ids = set()
    for row in rows:
        _validate_source_anchor(row, prompt, ids)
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
    return _canonical_scope(scope, prompt) and scope.get(KEY) != _receipt(scope)


def needs_saved_scope_review(authored, prompt):
    return isinstance(authored, dict) and needs_request_scope_review(
        authored.get("request_scope", {}), prompt)


def _new_identity(row):
    return (" ".join(row["statement"].split()).casefold(),
            " ".join(row["source_span"]["text"].split()).casefold())


@dataclass(frozen=True)
class CoverageServices:
    pages: Callable
    propose: Callable
    verify: Callable
    valid_candidate: Callable
    create_record: Callable


def _page_payload(scope, start, chunk, rejected, unresolved):
    end = start + len(chunk)
    rows = _source_rows(scope)
    accepted = [r for r in rows if r["source_span"]["start"] < end
                and start < r["source_span"]["end"]]
    return {"original_source_page": chunk, "page_start": start,
            "approved_features": accepted,
            "other_approved_features": [r for r in rows if r not in accepted],
            "unresolved_source_reports": unresolved, "rejected_candidates": rejected}


def _complete(row):
    if row["status"] != "complete":
        return False
    if any(str(row[key]).strip() for key in ("statement", "search_query", "source_quote")):
        raise ValueError("REQUEST_SCOPE_COVERAGE_COMPLETE_ENVELOPE_INVALID")
    return True


def _accept_record(scope, record, identities):
    identity = _new_identity(record)
    if identity in identities or any(r["requirement_id"] == record["requirement_id"]
                                     for r in scope["requirements"]):
        raise ValueError("REQUEST_SCOPE_COVERAGE_DUPLICATE: " + record["requirement_id"])
    identities.add(identity)
    scope["requirements"].append(record)


def _review_page(scope, start, chunk, services, identities, unresolved):
    rejected = []
    for _ in range(max(3, len(chunk) * 3)):
        payload = _page_payload(scope, start, chunk, rejected, unresolved)
        row = services.propose(payload)
        if _complete(row):
            return
        if not services.valid_candidate(row, chunk, identities):
            raise ValueError("REQUEST_SCOPE_COVERAGE_NO_PROGRESS: " + str(start))
        if not services.verify(payload, row):
            if any(item["statement"] == row["statement"] and item["source_quote"] == row["source_quote"]
                   for item in rejected):
                raise ValueError("REQUEST_SCOPE_COVERAGE_REJECTED_REPEAT: " + str(start))
            rejected.append(dict(row))
            continue
        _accept_record(scope, services.create_record(start, chunk, row), identities)
    raise ValueError("REQUEST_SCOPE_COVERAGE_FRONTIER_EXHAUSTED: " + str(start))


def review_request_scope(prompt, scope, *, services):
    """Reconcile every page, even fully quoted ones, before publishing new scope."""
    if not needs_request_scope_review(scope, prompt):
        return scope
    result = deepcopy(scope)
    unresolved = _unresolved_rows(result)
    identities = {_new_identity(row) for row in result["requirements"]}
    for start, chunk in services.pages(prompt):
        _review_page(result, start, chunk, services, identities, unresolved)
    added = new_request_features(scope, result)
    if added:
        result = {key: result[key] for key in ("schema_version", "requested_prompt", "requirements")}
    result[KEY] = _receipt(result)
    print("REQUEST_SCOPE_SEMANTIC_COVERAGE: " + json.dumps(
        {"added_requirements": [row["requirement_id"] for row in added],
         "total": len(result["requirements"]), "runtime_verified": False},
        ensure_ascii=False), flush=True)
    return result


def new_request_features(previous, reviewed):
    old_ids = {row["requirement_id"] for row in previous.get("requirements", ())}
    return [row for row in reviewed.get("requirements", ()) if row["requirement_id"] not in old_ids]


def lower_with_scope_repair(lower, plan, **kwargs):
    """Report exact prepared source feedback without bypassing the lowerer."""
    try:
        return lower(plan, **kwargs)
    except ValueError as exc:
        if (str(exc).startswith("CONSTRUCTION_SOURCE_REVIEW_REQUIRED:")
                and needs_request_scope_review(plan.request_scope, plan.requested_prompt)):
            raise RequestScopeRepairRequired(str(exc), plan) from exc
        raise
