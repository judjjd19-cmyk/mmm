"""Source-grounded, host-owned classification of persistence transfer records.

A free-text worksheet row is a *proposal*, not a native runtime hook binding.
Model-authored rows cannot claim ServerPlayerEvents.COPY_FROM merely because
they are stored under persistence.transfers. No request-language keywords or
prompt-specific examples influence native hook selection.

The host keeps all original user requirements. A misfiled design row can only
be excluded after semantic review against its source requirement and a separate
authored implementation obligation for the same requirement.
"""
from __future__ import annotations

import json
from hashlib import sha256
from collections.abc import Mapping
from copy import deepcopy
from typing import Any

from jsonschema import Draft202012Validator

_NATIVE_PLAYER_RESPAWN_EVENTS = frozenset({"respawn", "player_respawn"})
_TRANSFER_CLASSES = (
    "not_a_state_transfer",
    "player_respawn_transfer",
    "other_state_transfer",
)


def _source_requirements(request_scope: Mapping[str, Any]) -> dict[str, str]:
    lookup = {}
    for record in request_scope.get("requirements", ()):
        if not isinstance(record, Mapping):
            raise ValueError("PERSISTENCE_SOURCE_REQUIREMENT_INVALID")
        source_id = record.get("requirement_id")
        statement = (
            record.get("statement")
            or record.get("semantic_statement")
            or record.get("authored_text")
            or (record.get("source_span") or {}).get("text")
        )
        if not isinstance(source_id, str) or not source_id:
            raise ValueError("PERSISTENCE_SOURCE_REQUIREMENT_ID_REQUIRED")
        if not isinstance(statement, str) or not statement.strip():
            raise ValueError("PERSISTENCE_SOURCE_REQUIREMENT_TEXT_REQUIRED")
        if source_id in lookup:
            raise ValueError("PERSISTENCE_SOURCE_REQUIREMENT_DUPLICATE")
        lookup[source_id] = statement
    return lookup


def _other_authored_obligation(
    sections: Mapping[str, Any], owner: str, *, unscoped: bool = False,
) -> bool:
    """A misfiled worksheet row must not erase its only source obligation."""
    # A random record in the worksheet is not implementation evidence.
    # Require independent, source-owned behavioral outcome AND verification.
    # When the source ledger is absent (legacy/unscoped plans), do not infer
    # that arbitrary records cover the user's original request.
    outcome = False
    verification = False
    for section_name, section in sections.items():
        if not isinstance(section, Mapping):
            continue
        spec = section.get("specification")
        if not isinstance(spec, Mapping):
            continue
        for concern_name, rows in spec.items():
            if not isinstance(rows, list):
                continue
            if section_name == "behavior_contract" and concern_name in {
                "outputs", "success_postconditions",
            }:
                outcome = outcome or any(
                    isinstance(row, Mapping)
                    and (unscoped and "source_requirement_id" not in row
                         or row.get("source_requirement_id") == owner)
                    for row in rows
                )
            elif section_name == "verification" and concern_name in {
                "success_cases", "invariant_cases",
            }:
                verification = verification or any(
                    isinstance(row, Mapping)
                    and (unscoped and "source_requirement_id" not in row
                         or row.get("source_requirement_id") == owner)
                    for row in rows
                )
    return outcome and verification


def _transfer_response_schema(indices: tuple[int, ...]) -> dict[str, Any]:
    keys = [f"row_{index}" for index in indices]
    return {
        "type": "object",
        "properties": {
            key: {"type": "string", "enum": list(_TRANSFER_CLASSES)}
            for key in keys
        },
        "required": keys,
        "additionalProperties": False,
    }


def resolve_transfer_obligations(
    router: Any,
    sections: Mapping[str, Any],
    request_scope: Mapping[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Semantically review authored transfers, preserving source obligations.

    Only active transfer concerns require a review. One schema-closed page
    resolves multiple records. A live context-pressure exception can split
    a page, but cannot delete, truncate, or falsely approve an obligation.
    """
    updated = deepcopy(dict(sections))
    persistence = updated.get("persistence")
    if not isinstance(persistence, Mapping):
        return updated, []
    spec = persistence.get("specification")
    if not isinstance(spec, dict):
        return updated, []
    rows = spec.get("transfers")
    if not isinstance(rows, list) or not rows:
        return updated, []
    sources = _source_requirements(request_scope)
    # A plan with no feature ledger still has one original user request.
    # Do not force such small requests through a feature-ID repair loop.
    unscoped = not sources
    source_prompt = str(request_scope.get("requested_prompt") or "").strip()
    if unscoped and not source_prompt:
        raise ValueError(
            "PERSISTENCE_TRANSFER_SOURCE_UNRESOLVED: missing original request"
        )
    unscoped_id = (
        "request_" + sha256(source_prompt.encode("utf-8")).hexdigest()[:16]
        if unscoped else ""
    )
    source_input: list[dict[str, Any]] = []
    for index, row in enumerate(rows):
        if not isinstance(row, Mapping):
            raise ValueError(f"PERSISTENCE_TRANSFER_ROW_INVALID: {index}")
        owner = row.get("source_requirement_id")
        if sources:
            if not isinstance(owner, str) or owner not in sources:
                raise ValueError(
                    "PERSISTENCE_TRANSFER_SOURCE_UNBOUND: "
                    f"record {index} lacks a verified request requirement owner"
                )
        elif owner is not None:
            raise ValueError(
                "PERSISTENCE_TRANSFER_SOURCE_UNBOUND: "
                f"record {index} claims a feature ID absent from the source ledger"
            )
        else:
            owner = unscoped_id
        source_input.append({
            "row_index": index,
            "authored_record": dict(row),
            "source_requirement_id": owner,
            "source_requirement": sources[owner] if sources else source_prompt,
        })
    from .fixed_template_generation import generate_fixed_template_value
    from .model_output_atomicity_contract import structured_output_token_ceiling
    from .llama_finish_reason_contract import (
        CONTEXT_PRESSURE, completion_boundary_error,
    )

    decisions: dict[int, str] = {}

    def evaluate_page(page: tuple[int, ...]) -> None:
        if not page:
            return
        schema = _transfer_response_schema(page)
        try:
            output_ceiling = structured_output_token_ceiling(schema)
        except (ValueError, RuntimeError):
            if len(page) == 1:
                raise
            middle = len(page) // 2
            evaluate_page(page[:middle])
            evaluate_page(page[middle:])
            return
        try:
            response = generate_fixed_template_value(
                router, "planner",
                (
                    {"role": "system", "content": (
                        "Classify existing persistence worksheet records by "
                        "their ACTUAL semantics and the original source requirement. "
                        "Do not create or remove requirements. "
                        "not_a_state_transfer means the record describes an ordinary "
                        "event, saving/loading, migration or other behavior with no "
                        "copying of state across runtime owner lifecycles. "
                        "player_respawn_transfer means copying player-owned state "
                        "from an old player identity to a new player identity during "
                        "Minecraft player respawn. other_state_transfer means a genuine "
                        "state-copy obligation requiring a different runtime hook. "
                        "Select exactly one class for each host-owned row key, "
                        "without changing or rewriting any row."
                    )},
                    {"role": "user", "content": json.dumps(
                        {"records": [source_input[index] for index in page]},
                        ensure_ascii=False, sort_keys=True,
                    )},
                ),
                response_schema=schema,
                enable_tools=False,
                description="Classify source-owned persistence transfer obligations.",
                output_token_ceiling=output_ceiling,
            )
        except Exception as exc:
            boundary = completion_boundary_error(exc)
            if boundary is None or boundary.kind != CONTEXT_PRESSURE or len(page) == 1:
                raise
            middle = len(page) // 2
            evaluate_page(page[:middle])
            evaluate_page(page[middle:])
            return
        Draft202012Validator(schema).validate(response)
        decisions.update({
            index: response[f"row_{index}"] for index in page
        })

    # This is only a model transport page, never a limit on total obligations.
    # Complete pages are formed until every input row is classified.
    for offset in range(0, len(rows), 8):
        evaluate_page(tuple(range(offset, min(len(rows), offset + 8))))

    kept = []
    rejected = []
    for index, row in enumerate(rows):
        classification = decisions[index]
        owner = source_input[index]["source_requirement_id"]
        if classification == "not_a_state_transfer":
            if not _other_authored_obligation(
                updated, owner, unscoped=unscoped,
            ):
                raise ValueError(
                    "PERSISTENCE_TRANSFER_UNVERIFIED_EXCLUSION: "
                    f"record {index} has no separately authored gameplay "
                    "obligation for its source requirement"
                )
            rejected.append({
                "classification": classification,
                "source_requirement_id": owner,
                "record": deepcopy(row),
            })
            continue
        if classification == "other_state_transfer":
            # Never reinterpret a genuine non-respawn transfer as a respawn
            # merely because its event happens to share that spelling.
            raise ValueError(
                "PERSISTENCE_TRANSFER_BACKEND_UNSUPPORTED: "
                f"record {index} is a genuine state transfer but the "
                "native state_store only implements copying player-owned "
                "state on player respawn. Preserve the source requirement "
                "until an executable backend is bound."
            )
        if classification == "player_respawn_transfer":
            if str(row.get("event") or "").strip().casefold() not in _NATIVE_PLAYER_RESPAWN_EVENTS:
                raise ValueError(
                    "PERSISTENCE_TRANSFER_NATIVE_EVENT_MISMATCH: "
                    f"record {index} was classified as player respawn, "
                    "but its event is not a host-supported player respawn ABI"
                )
            state_rows = (
                updated.get("state_model", {})
                .get("specification", {}).get("variables", ())
            )
            if not any(
                isinstance(variable, Mapping)
                and str(variable.get("owner") or "").strip() == "player"
                for variable in state_rows
            ):
                raise ValueError(
                    "PERSISTENCE_TRANSFER_PLAYER_STATE_UNBOUND: "
                    f"record {index} claims player respawn transfer without "
                    "any canonical player-owned state"
                )
        kept.append(deepcopy(row))
    spec["transfers"] = kept
    return updated, rejected


def assert_supported_transfer_coverage(
    sections: Mapping[str, Any] | None,
) -> None:
    """Only a concrete runtime ABI can justify host state-store coverage."""
    if not isinstance(sections, Mapping):
        return
    persistence = sections.get("persistence")
    if not isinstance(persistence, Mapping):
        return
    spec = persistence.get("specification")
    if not isinstance(spec, Mapping):
        return
    rows = spec.get("transfers", ())
    if not isinstance(rows, (list, tuple)):
        raise ValueError("TYPED_STATE_TRANSFER_ROWS_INVALID")
    for index, row in enumerate(rows):
        if not isinstance(row, Mapping):
            raise ValueError(f"TYPED_STATE_TRANSFER_ROW_INVALID: {index}")
        event = str(row.get("event") or "").strip().casefold()
        if event not in _NATIVE_PLAYER_RESPAWN_EVENTS:
            raise ValueError(
                "TYPED_STATE_TRANSFER_HOOK_UNSUPPORTED: "
                f"persistence.transfers[{index}] event={row.get('event')!r}; "
                "the native state_store implements player respawn only"
            )
