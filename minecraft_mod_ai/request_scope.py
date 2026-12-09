"""Request-first feature decomposition with local task-template RAG.

The original request remains the scope authority. Each small-model response
identifies one feature or ends the page; a predicted count never forces it to
invent or repeat features. Recovery preserves source text instead of aborting.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from collections.abc import Mapping
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .source_quote_contract import _source_quote_bounds
from .fixed_template_generation import generate_fixed_template_value
from .rag_index import ProjectRAGIndex
from .task_template_catalog import RUNTIME_TEMPLATE_ROOT
from .structured_output import StructuredOutputValidationError

_FEATURE_SCHEMA = {
    "type": "object", "properties": {
        "status": {"type": "string", "enum": ["complete", "feature"]},
        "statement": {"type": "string", "maxLength": 256},
        "search_query": {"type": "string", "maxLength": 96},
        "source_quote": {"type": "string", "maxLength": 192},
        "implementation_role": {"type": "string", "enum": ["gameplay", "interface", "infrastructure"]},
    }, "required": ["status", "statement", "search_query", "source_quote", "implementation_role"],
    "additionalProperties": False,
}


def _template_rag() -> ProjectRAGIndex:
    roots = [RUNTIME_TEMPLATE_ROOT / name for name in ("design", "translation", "minecraft")]
    identity = hashlib.sha256()
    for root in roots:
        for path in sorted(root.rglob("*.yaml")):
            identity.update(str(path.relative_to(RUNTIME_TEMPLATE_ROOT)).encode())
            identity.update(path.read_bytes())
    revision = identity.hexdigest()
    directory = Path(os.environ.get("MMM_REQUEST_RAG_DIR", ".mmm/request-rag"))
    index = ProjectRAGIndex(directory / "templates.sqlite")
    index.build(roots, metadata={
        "minecraft_version": "target-neutral", "loader": "target-neutral",
        "mapping_namespace": "official", "java_version": "not-bound",
        "license": "MIT", "source_commit": revision,
        "source_kind": "host_task_templates",
    })
    return index


def _references(index: ProjectRAGIndex | None, query: str) -> list[dict[str, Any]]:
    if index is None:
        return []
    try:
        hits = index.search(query, limit=2)
    except (OSError, ValueError, RuntimeError, sqlite3.Error):
        return []
    return [{**asdict(hit), "text": hit.text[:800],
             "authority": "task_template_reference_only"} for hit in hits]


def _request_chunks(prompt: str, *, limit: int = 768):
    """Bound input pages without dropping any source characters."""
    start = 0
    while start < len(prompt):
        end = min(start + limit, len(prompt))
        if end < len(prompt):
            boundary = max(prompt.rfind("\n", start + limit // 2, end),
                           prompt.rfind(" ", start + limit // 2, end))
            if boundary > start:
                end = boundary + 1
        yield start, prompt[start:end]
        start = end


def _identity(row: Mapping[str, Any]) -> tuple[str, str]:
    return tuple(" ".join(str(row[key]).split()).casefold()
                 for key in ("statement", "source_quote"))


def _uncovered_source(chunk: str, prior: list[dict[str, Any]]) -> str:
    remaining = chunk
    for quote in dict.fromkeys(row["source_quote"] for row in prior):
        bounds = _source_quote_bounds(remaining, quote)
        if bounds is not None:
            left, right = bounds
            remaining = remaining[:left] + " " * (right - left) + remaining[right:]
    return remaining


def _feature_messages(context: str, chunk: str, prior: list[dict[str, Any]], repair_note: str):
    return (
        {"role": "system", "content": (
            "Identify the next separately actionable Minecraft mod feature in source order. "
            "Split different player actions and stages into distinct features. Include exploration, combat and progression wherever requested. "
            "Return status=feature with a complete compact English statement, a short "
            "English mod/source search query, and a verbatim original source quote. "
            "Classify it as gameplay, interface, or infrastructure. Use interface only "
            "when the feature itself is a screen or UI. Distinct features may share "
            "a quote only when there are distinct explicit actions. Choose the narrowest "
            "original contiguous quote supporting that action. Do not turn an implementation "
            "detail or optional related mechanic into a new user feature. Only when every "
            "requested action is covered, return status=complete with "
            "empty statement, search_query and source_quote. Constraints alone need "
            "no additional feature. Do not repeat features or invent mechanics to "
            "fill a count. RAG examples provide guidance, not user requirements."
        )},
        {"role": "user", "content": context
         + "\nAlready identified features (do not repeat):\n"
         + json.dumps([{"statement": row["statement"], "source_quote": row["source_quote"]}
                       for row in prior[-8:]], ensure_ascii=False, separators=(",", ":"))
         + "\nStill-unquoted original words (guidance; shared quotes may have further features):\n"
         + _uncovered_source(chunk, prior) + repair_note},
    )


def _new_feature(row: Mapping[str, Any], chunk: str, identities: set[tuple[str, str]]) -> bool:
    return (
        all(str(row[key]).strip() for key in ("statement", "search_query", "source_quote"))
        and _source_quote_bounds(chunk, row["source_quote"]) is not None
        and _identity(row) not in identities
    )


def _source_action_families(chunk):
    """Ignore artifact-request framing when counting gameplay obligations."""
    from .request_requirements import detected_action_families
    return set(detected_action_families(re.sub(
        r"모드(?:를|을)?\s*만들\S*|\b(?:make|create|build)\s+(?:a|an|the)\s+mod\b",
        "", chunk, flags=re.IGNORECASE)))


def _requires_feature_ownership_review(chunk, row, prior):
    """A new paraphrase of an already claimed quote is not a new obligation.

    Keep distinct source actions sharing a span. Only uncertain overlapping
    claims need semantic adjudication; never require disjoint character spans.
    """
    if not prior:
        return False
    quote = row["source_quote"]
    bounds = _source_quote_bounds(chunk, quote)
    if bounds is None:
        return False
    for item in prior:
        old = _source_quote_bounds(chunk, item["source_quote"])
        if old is not None and bounds[0] < old[1] and old[0] < bounds[1]:
            break
    else:
        return False
    from .request_requirements import detected_action_families
    source_actions = _source_action_families(chunk)
    covered = set().union(*(set(detected_action_families(x["statement"])) for x in prior))
    proposed = set(detected_action_families(row["statement"]))
    return not (proposed & source_actions - covered)


def _review_overlapping_feature(router, chunk, row, prior, budget):
    """Require source entailment, not merely a different English statement."""
    schema = {
        "type": "object", "properties": {
            "feature_ownership": {"type": "string", "enum": [
                "distinct_explicit_action", "duplicate_or_unsupported"]},
        }, "required": ["feature_ownership"], "additionalProperties": False,
    }
    if budget is not None:
        budget.consume("request_scope.overlap_ownership_review")
    try:
        answer = generate_fixed_template_value(
            router, "planner", (
                {"role": "system", "content": (
                    "Independently verify the candidate against the original request. "
                    "Approve only a distinct action explicitly requested by the user "
                    "and not represented by an accepted feature. A new implementation "
                    "detail, prerequisite, optional enhancement or paraphrase is not "
                    "a new feature. A shared verbatim quote is not evidence of a "
                    "new action by itself. Reject unsupported or duplicate claims."
                )},
                {"role": "user", "content": json.dumps({
                    "original_source": chunk,
                    "candidate": {"statement": row["statement"], "source_quote": row["source_quote"]},
                    "accepted_features": [{"statement": item["statement"],
                        "source_quote": item["source_quote"]} for item in prior],
                }, ensure_ascii=False, sort_keys=True)},
            ), response_schema=schema, enable_tools=False,
            description="Verify distinct source-owned overlapping feature.",
        )
    except (StructuredOutputValidationError, ValueError):
        return False
    return answer.get("feature_ownership") == "distinct_explicit_action"


def _feature_record(prompt: str, start: int, chunk: str, row: Mapping[str, Any], index: Any):
    quote = str(row["source_quote"])
    bounds = _source_quote_bounds(chunk, quote)
    offset, end = bounds if bounds is not None else (0, len(chunk))
    source_text = chunk[offset:end]
    source_start = start + offset
    digest = hashlib.sha256(
        f"{prompt}\0{source_start}\0{start + end}\0{row['statement']}".encode()
    ).hexdigest()[:16]
    return {
        "requirement_id": "request_" + digest,
        "statement": row["statement"], "search_query": row["search_query"],
        "implementation_role": row["implementation_role"],
        "source_span": {"text": source_text, "start": source_start,
                        "end": source_start + len(source_text)},
        "rag_references": _references(index, str(row["search_query"])),
    }


def _uncovered_spans(chunk: str, prior: list[dict[str, Any]]):
    covered = bytearray(len(chunk))
    for quote in dict.fromkeys(row["source_quote"] for row in prior):
        bounds = _source_quote_bounds(chunk, quote)
        if bounds is not None:
            offset, end = bounds
            covered[offset:end] = bytes([1]) * (end - offset)
    offset = 0
    while offset < len(chunk):
        if covered[offset]:
            offset += 1
            continue
        end = offset + 1
        while end < len(chunk) and not covered[end]:
            end += 1
        yield offset, chunk[offset:end]
        offset = end


def _source_recovery(prompt: str, start: int, chunk: str, prior: list[dict[str, Any]], index: Any):
    """Keep actual unquoted request text in the ledger if decomposition stalls."""
    for span_start, source in _uncovered_spans(chunk, prior):
        for offset, text in _request_chunks(source, limit=192):
            trimmed = text.strip()
            if not any(char.isalnum() for char in trimmed):
                continue
            source_start = start + span_start + offset + len(text) - len(text.lstrip())
            row = {"statement": trimmed, "search_query": trimmed[:96],
                   "source_quote": trimmed, "implementation_role": "gameplay"}
            record = _feature_record(prompt, source_start, trimmed, row, index)
            record["source_recovery"] = True
            yield record


def _missing_action_families(chunk: str, prior: list[dict[str, Any]]) -> tuple[str, ...]:
    """Detect an early model-complete without assigning new gameplay semantics.

    The model can finish a page only after its authored feature statements
    account for the explicit action families visible in the original source.
    This is a conservative coverage signal, never a source of invented rules.
    """
    from .request_requirements import detected_action_families

    expected = sorted(_source_action_families(chunk))
    if not expected:
        return ()
    covered = set()
    for item in prior:
        covered.update(detected_action_families(str(item.get("statement") or "")))
    return tuple(family for family in expected if family not in covered)


def _recover_quoted_action_families(
    prompt: str,
    start: int,
    chunk: str,
    families: tuple[str, ...],
    index: Any,
) -> list[dict[str, Any]]:
    """Preserve exact authored clauses when the model falsely reports complete.

    A single broad source_quote may span many independent actions, making a
    whitespace-only uncovered-spans fallback useless. Select clauses around
    the original verb anchors, without authoring a fabricated game mechanic.
    """
    from .request_requirements import _ACTION_FAMILIES, _ENGLISH_ACTION_PATTERNS

    originals = dict(_ACTION_FAMILIES)
    found: list[dict[str, Any]] = []
    identities: set[tuple[int, int]] = set()
    for family in families:
        matcher = originals.get(family)
        hit = matcher.search(chunk) if matcher is not None else None
        if hit is None:
            english = _ENGLISH_ACTION_PATTERNS.get(family)
            hit = english.search(chunk) if english is not None else None
        if hit is None:
            continue
        # Preserve negation/objects by retaining the full source clause. Only
        # punctuation and explicit conjunctions are used as safe boundaries.
        bounds = list(re.finditer(
            r"[,;.!?\n]|\b(?:and|then)\b|그리고|및", chunk, flags=re.IGNORECASE
        ))
        left = max(
            (mark.end() for mark in bounds if mark.end() <= hit.start()),
            default=0,
        )
        right = min(
            (mark.start() for mark in bounds if mark.start() >= hit.end()),
            default=len(chunk),
        )
        if right - left > 160:
            left = max(left, hit.start() - 64)
            right = min(right, hit.end() + 64)
        clause = chunk[left:right]
        quote = clause.strip()
        if not quote:
            continue
        span_start = left + len(clause) - len(clause.lstrip())
        key = (span_start, span_start + len(quote))
        if key in identities:
            continue
        identities.add(key)
        record = _feature_record(
            prompt, start, chunk,
            {
                "statement": quote,
                "search_query": quote[:96],
                "source_quote": quote,
                "implementation_role": "gameplay",
            },
            index,
        )
        record["source_recovery"] = True
        found.append(record)
    return found


def _completed_scope_has_independent_residue(
    router: Any, chunk: str, prior: list[dict[str, Any]],
    *, budget: Any = None,
) -> bool:
    """Adjudicate unclaimed source without treating every residual noun as work.

    A model's complete marker does not prove source coverage. An invalid
    independent review fails toward exact source recovery, not dropping data.
    The original full requested_prompt remains immutable either way.
    """
    residual = [
        text.strip() for _position, text in _uncovered_spans(chunk, prior)
        if any(character.isalnum() for character in text)
    ]
    if not residual:
        return False
    schema = {
        "type": "object",
        "properties": {
            "remaining_source": {
                "type": "string",
                "enum": ["independent_feature", "supporting_context"],
            },
        },
        "required": ["remaining_source"],
        "additionalProperties": False,
    }
    evidence = {
        "original_source": chunk,
        "accepted_features": [
            {"statement": item["statement"],
             "source_quote": item["source_quote"]}
            for item in prior
        ],
        "unclaimed_original_spans": residual,
    }
    if budget is not None:
        budget.consume("request_scope.unclaimed_source_review")
    try:
        response = generate_fixed_template_value(
            router, "planner", (
                {"role": "system", "content": (
                    "Review the unclaimed ORIGINAL SOURCE independently from "
                    "the previous model completion. independent_feature means "
                    "at least one unclaimed span specifies a distinct new "
                    "user-requested behavior or action. supporting_context "
                    "means the spans only supply shared constraints, "
                    "qualifiers, or artifact type names. Never invent a "
                    "gameplay feature from a leftover noun; when uncertain "
                    "use independent_feature to keep its exact source."
                )},
                {"role": "user", "content": json.dumps(
                    evidence, ensure_ascii=False, sort_keys=True,
                )},
            ), response_schema=schema, enable_tools=False,
            description="Review unclaimed original request context.",
        )
    except (StructuredOutputValidationError, ValueError):
        return True
    return response.get("remaining_source") != "supporting_context"


def _collect_overlap_review(pending, chunk, row, prior, record):
    if _requires_feature_ownership_review(chunk, row, prior):
        pending.append((record["requirement_id"], chunk, dict(row), list(prior)))


def _publish_reviewed_features(router, prompt, features, pending, index, budget):
    if not pending:
        return features
    from .parallel_model_tasks import deterministic_model_map
    # Independent judgments can use measured model slots, rather than imposing
    # one extra blocking model turn on every candidate in the extraction loop.
    def review(item):
        identity, chunk, row, prior = item
        return identity, _review_overlapping_feature(router, chunk, row, prior, budget)

    verdicts = dict(deterministic_model_map(router, pending, review,
                                           thread_name_prefix="request-overlap-review"))
    approved = [row for row in features if verdicts.get(row["requirement_id"], True)]
    # A rejected overlapping claim might have covered an independent clause.
    # Re-establish action coverage against only the approved source ledger.
    missing = _missing_action_families(prompt, approved)
    if missing:
        recovered = _recover_quoted_action_families(prompt, 0, prompt, missing, index)
        approved.extend(recovered)
    return approved


def author_request_scope(router: Any, prompt: str, *, budget: Any = None) -> dict[str, Any]:
    """Identify requested features without making extraction a production gate."""
    try:
        index = _template_rag()
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        index = None
        print(f"REQUEST_RAG: unavailable ({type(exc).__name__}); preserving request", flush=True)
    features: list[dict[str, Any]] = []
    pending_reviews = []
    for start, chunk in _request_chunks(prompt):
        context = (
            "Original request (scope authority):\n" + chunk
            + "\n\nLocal task-template RAG (guidance, no target API authority):\n"
            + json.dumps(_references(index, chunk), ensure_ascii=False, separators=(",", ":"))
        )
        prior: list[dict[str, Any]] = []
        identities: set[tuple[str, str]] = set()
        repeats = 0
        premature_completions = 0
        repair_note = ""
        # One ordered response loop handles both progress and recovery. A finite
        # source page cannot cause endless paraphrases; exhaustion keeps its text.
        for _ in range(max(3, len(chunk) * 3)):
            if budget is not None:
                budget.consume("request_scope.feature")
            try:
                row = generate_fixed_template_value(
                    router, "planner", _feature_messages(context, chunk, prior, repair_note),
                    response_schema=_FEATURE_SCHEMA, enable_tools=False,
                )
            except StructuredOutputValidationError:
                features.extend(_source_recovery(prompt, start, chunk, prior, index))
                break
            if row["status"] == "complete":
                # A small model's terminal marker is not proof that it found
                # every feature. Any remaining original source characters
                # must remain in the requirement ledger, including semantics
                # outside the host's known action-family vocabulary.
                if any(str(row[key]).strip()
                       for key in ("statement", "search_query", "source_quote")):
                    features.extend(_source_recovery(
                        prompt, start, chunk, prior, index))
                    break
                missing_families = _missing_action_families(chunk, prior)
                if not missing_families:
                    if _completed_scope_has_independent_residue(
                        router, chunk, prior, budget=budget,
                    ):
                        features.extend(_source_recovery(
                            prompt, start, chunk, prior, index,
                        ))
                    break
                premature_completions += 1
                if premature_completions >= 3:
                    # A long quote can cover several independent verbs while
                    # its single statement expresses only one feature. Recover
                    # the exact original action clauses, then any remaining
                    # source text not already claimed by those clauses.
                    recovered = _recover_quoted_action_families(
                        prompt, start, chunk, missing_families, index
                    )
                    features.extend(recovered)
                    claimed = [
                        {"source_quote": item["source_span"]["text"]}
                        for item in recovered
                    ]
                    features.extend(_source_recovery(
                        prompt, start, chunk, prior + claimed, index
                    ))
                    break
                repair_note = (
                    "\nThe page is not complete: explicit action families still "
                    "unrepresented by your feature statements: "
                    + ", ".join(missing_families)
                    + ". Extract source-backed missing actions individually, "
                    "without inventing features, or explain them through a "
                    "faithful verbatim quote in a new feature."
                )
                continue
            if not _new_feature(row, chunk, identities):
                repeats += 1
                if repeats < 3:
                    repair_note = (
                        "\nThe previous feature was already covered, empty, or not quoted "
                        "from this source. Extract a different feature from the remaining "
                        "source, or return status=complete if none remains."
                    )
                    continue
                features.extend(_source_recovery(prompt, start, chunk, prior, index))
                break
            identities.add(_identity(row))
            record = _feature_record(prompt, start, chunk, row, index)
            _collect_overlap_review(pending_reviews, chunk, row, prior, record)
            prior.append(dict(row))
            features.append(record)
            repeats = 0
            repair_note = ""
        else:
            features.extend(_source_recovery(prompt, start, chunk, prior, index))
    features = _publish_reviewed_features(router, prompt, features, pending_reviews, index, budget)
    recovered = sum(bool(row.get("source_recovery")) for row in features)
    print(f"REQUEST_SCOPE: features={len(features)} source_recovery={recovered}; original request preserved", flush=True)
    scope = {"schema_version": "mmm/request-scope-v1", "requested_prompt": prompt,
             "requirements": features}
    # Planning is user-facing design authoring, not production construction.
    # Generate observable behavior tasks later from these preserved source spans.
    return scope


def request_scope_context(scope: Mapping[str, Any]) -> str:
    rows = scope.get("requirements", ())
    if not rows:
        return ""
    return (
        "\n\nORIGINAL REQUEST FEATURES (preserve every feature across all subsystems):\n"
        + json.dumps([{
            "requirement_id": row["requirement_id"], "statement": row["statement"],
            "source_text": row.get("source_span", {}).get("text", ""),
        } for row in rows], ensure_ascii=False, separators=(",", ":"))
        + "\nA worksheet concern is a bounded supporting view. It cannot exclude "
        "features that belong to another subsystem. Use complete compact sentences.\n"
    )


def _coverage_call(router, budget, stage, payload, instructions, schema):
    if budget is not None:
        budget.consume("request_scope." + stage)
    from .fixed_template_generation import _validate_native_arguments
    result = router.generate_structured_data(
        "planner", [{"role": "system", "content": instructions},
                    {"role": "user", "content": json.dumps(payload, ensure_ascii=False,
                                                             separators=(",", ":"))}],
        data_name=stage, parameters=schema)
    return _validate_native_arguments(result, schema)


def _propose_coverage_feature(router, budget, payload):
    return _coverage_call(router, budget, "request_scope_semantic_coverage", payload,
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


def _verify_coverage_feature(router, budget, payload, candidate):
    verification_schema = {"type": "object", "properties": {
        "decision": {"type": "string", "enum": ["missing_required", "already_covered_or_unsupported"]}},
        "required": ["decision"], "additionalProperties": False}
    verification = _coverage_call(router, budget, "request_scope_missing_feature_verification",
        {**payload, "candidate": dict(candidate)},
        "Verify this proposed addition independently from the extraction. "
        "Approve only if the original source expressly requests this operation "
        "and none of the approved statements already implement its meaning. "
        "Do not approve an optional enhancement, paraphrase, condition alone, "
        "or a new mechanic. The quote alone is insufficient evidence.",
        verification_schema)
    return verification["decision"] == "missing_required"


def review_request_scope(router, prompt, scope, *, budget=None):
    """Bind the pure coverage frontier to the existing request-authoring services."""
    from functools import partial
    from .request_scope_coverage import CoverageServices, needs_request_scope_review
    from .request_scope_coverage import review_request_scope as reconcile
    if not needs_request_scope_review(scope, prompt):
        return scope
    index = None
    attempted = False

    def create_record(start, chunk, row):
        nonlocal index, attempted
        if not attempted:
            attempted = True
            try:
                index = _template_rag()
            except (OSError, ValueError, RuntimeError, sqlite3.Error):
                index = None
        return _feature_record(prompt, start, chunk, row, index)

    return reconcile(prompt, scope, services=CoverageServices(
        pages=_request_chunks,
        propose=partial(_propose_coverage_feature, router, budget),
        verify=partial(_verify_coverage_feature, router, budget),
        valid_candidate=_new_feature, create_record=create_record,
    ))
