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
from .source_transfer_intent import classify_source_transfer_intent

_NATIVE_PLAYER_RESPAWN_EVENTS = frozenset({"respawn", "player_respawn"})
_TRANSFER_CLASSES = (
    "not_a_state_transfer",
    "player_respawn_transfer",
    "other_state_transfer",
)


def _binding_receipt(
    row: Mapping[str, Any],
    source_requirement: str,
    state_rows: tuple[Mapping[str, Any], ...],
    *,
    original_source_excerpt: str = "",
) -> str:
    """Host-owned integrity binding for exact source/ABI/state membership.

    This is a validity fingerprint, not a claim that a model decision proves
    gameplay works. A change to the requirement, row or state table invalidates
    a cached binding instead of silently reusing stale player UUID copying.
    """
    authored = {
        key: value for key, value in row.items()
        if key not in {"transfer_binding_receipt"}
    }
    player_state = [
        dict(record)
        for record in state_rows
        if isinstance(record, Mapping)
        and str(record.get("owner") or "").strip() == "player"
    ]
    payload = {
        "source_requirement": source_requirement,
        "original_source_excerpt": original_source_excerpt,
        "authored_transfer": authored,
        "player_state": player_state,
        # Change the receipt ABI when the authority for transfer classification
        # changes. A pre-source-audit receipt must never bypass independent
        # source-only semantic verification through a saved typed plan.
        "abi": "fabric-player-respawn-copy-from-v3-source-span",
    }
    data = json.dumps(
        payload, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), default=str,
    ).encode("utf-8")
    return "sha256:" + sha256(data).hexdigest()


def transfer_bindings_are_host_verified(
    sections: Mapping[str, Any],
    request_scope: Mapping[str, Any],
) -> bool:
    """Reuse a saved semantic binding only if its entire source proof is intact."""
    persistence = sections.get("persistence")
    spec = persistence.get("specification") if isinstance(persistence, Mapping) else None
    rows = spec.get("transfers", ()) if isinstance(spec, Mapping) else ()
    if not isinstance(rows, (list, tuple)) or not rows:
        return False
    sources = _source_requirements(request_scope)
    original_excerpts = _original_source_excerpts(request_scope)
    original = str(request_scope.get("requested_prompt") or "").strip()
    state = sections.get("state_model")
    specification = state.get("specification") if isinstance(state, Mapping) else None
    variables = tuple(specification.get("variables", ())) if isinstance(specification, Mapping) else ()
    player_names = {
        str(value.get("name") or "").strip()
        for value in variables if isinstance(value, Mapping)
        and str(value.get("owner") or "").strip() == "player"
    }
    if not player_names or "" in player_names:
        return False
    for row in rows:
        if not isinstance(row, Mapping):
            return False
        if str(row.get("event") or "").strip().casefold() not in _NATIVE_PLAYER_RESPAWN_EVENTS:
            return False
        selected = row.get("transfer_state_names")
        if (
            not isinstance(selected, list) or not selected
            or any(not isinstance(name, str) for name in selected)
            or len(selected) != len(set(selected))
            or any(name not in player_names for name in selected)
        ):
            return False
        owner = row.get("source_requirement_id")
        if sources:
            if not isinstance(owner, str) or owner not in sources:
                return False
            source = sources[owner]
        else:
            if not original or owner is not None:
                return False
            source = original
        if row.get("transfer_binding_receipt") != _binding_receipt(
            row, source, variables,
            original_source_excerpt=original_excerpts.get(owner, ""),
        ):
            return False
    return True


def _original_source_excerpts(
    request_scope: Mapping[str, Any],
) -> dict[str, str]:
    """Return verbatim user request spans; never treat feature summaries as proof."""
    result: dict[str, str] = {}
    for record in request_scope.get("requirements", ()):
        if not isinstance(record, Mapping):
            continue
        owner = record.get("requirement_id")
        span = record.get("source_span")
        if isinstance(owner, str) and isinstance(span, Mapping):
            text = str(span.get("text") or "").strip()
            if text:
                result[owner] = text
    return result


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


def _choose_respawn_transfer_state_names(
    router: Any,
    *,
    request: Mapping[str, Any],
    state_rows: tuple[Mapping[str, Any], ...],
) -> tuple[str, ...]:
    """Evaluate every canonical player state for one native respawn obligation.

    True/false membership decisions are host-indexed, schema-closed and
    partitioned by active decoder capacity. No arbitrary first-N state
    selection, role-name synonym matching or copying of unrelated state.
    """
    player_rows = tuple(
        row for row in state_rows
        if isinstance(row, Mapping)
        and str(row.get("owner") or "").strip() == "player"
    )
    names = tuple(str(row.get("name") or "").strip() for row in player_rows)
    if not names or any(not name for name in names) or len(names) != len(set(names)):
        raise ValueError(
            "PERSISTENCE_TRANSFER_PLAYER_STATE_UNBOUND: cannot select "
            "respawn state without unique canonical player-owned variables"
        )
    from .fixed_template_generation import generate_fixed_template_value
    from .llama_finish_reason_contract import (
        CONTEXT_PRESSURE, completion_boundary_error,
    )
    from .model_output_atomicity_contract import effective_structured_output_token_ceiling

    accepted: list[str] = []

    def decide(indices: tuple[int, ...]) -> None:
        if not indices:
            return
        keys = [f"v{index}" for index in indices]
        schema = {
            "type": "object",
            "properties": {key: {"type": "boolean"} for key in keys},
            "required": keys,
            "additionalProperties": False,
        }
        try:
            ceiling = effective_structured_output_token_ceiling(schema)
        except (ValueError, RuntimeError):
            if len(indices) <= 1:
                raise
            pivot = len(indices) // 2
            decide(indices[:pivot])
            decide(indices[pivot:])
            return
        try:
            reply = generate_fixed_template_value(
                router, "planner",
                (
                    {"role": "system", "content": (
                        "Decide whether each listed, canonical player-owned state "
                        "variable must be copied from old to new player identity "
                        "on respawn to satisfy THIS exact original source requirement. "
                        "True ONLY when this state is required to persist across "
                        "the respawn; false otherwise. Do not assume all player "
                        "variables are transferred. Return every host-defined key."
                    )},
                    {"role": "user", "content": json.dumps({
                        "source_requirement": request["source_requirement"],
                        "authored_transfer": {
                            key: value
                            for key, value in request["authored_record"].items()
                            if key not in {"transfer_state_names", "transfer_binding_receipt"}
                        },
                        "candidate_states": [
                            {"key": f"v{index}",
                             "name": names[index],
                             "type": player_rows[index].get("type"),
                             "unit": player_rows[index].get("unit")}
                            for index in indices
                        ],
                    }, ensure_ascii=False, sort_keys=True, default=str)},
                ),
                response_schema=schema,
                enable_tools=False,
                description="Bind one respawn transfer to exact canonical player state keys.",
                output_token_ceiling=ceiling,
            )
        except Exception as exc:
            boundary = completion_boundary_error(exc)
            if boundary is None or boundary.kind != CONTEXT_PRESSURE or len(indices) <= 1:
                raise
            pivot = len(indices) // 2
            decide(indices[:pivot])
            decide(indices[pivot:])
            return
        Draft202012Validator(schema).validate(reply)
        accepted.extend(names[index] for index in indices if reply[f"v{index}"])

    for offset in range(0, len(player_rows), 8):
        decide(tuple(range(offset, min(len(player_rows), offset + 8))))
    if not accepted:
        raise ValueError(
            "PERSISTENCE_TRANSFER_STATE_SELECTION_EMPTY: source-required "
            "respawn transfer cannot be implemented without an exact "
            "canonical player-state binding"
        )
    return tuple(accepted)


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
    original_excerpts = _original_source_excerpts(request_scope)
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
            "original_source_excerpt": original_excerpts.get(owner, ""),
        })
    from .fixed_template_generation import generate_fixed_template_value
    from .model_output_atomicity_contract import effective_structured_output_token_ceiling
    from .llama_finish_reason_contract import (
        CONTEXT_PRESSURE, completion_boundary_error,
    )

    # Source-first authority: a model-authored copy_rule cannot itself prove
    # that the user asked to copy state between distinct runtime identities.
    # Review each source requirement ONCE, without presenting any worksheet row.
    # A false transfer row is discarded only after the independent behavioral
    # obligation + verification coverage check below.
    source_intents: dict[str, str] = {}
    for item in source_input:
        owner = item["source_requirement_id"]
        if owner not in source_intents:
            original_excerpt = item["original_source_excerpt"]
            source_intents[owner] = classify_source_transfer_intent(
                router, item["source_requirement"],
                **({"original_source_excerpt": original_excerpt}
                   if original_excerpt else {}),
            )

    decisions: dict[int, str] = {
        item["row_index"]: "not_a_state_transfer"
        for item in source_input
        if source_intents[item["source_requirement_id"]] == "not_a_state_transfer"
    }

    def evaluate_page(page: tuple[int, ...]) -> None:
        if not page:
            return
        schema = _transfer_response_schema(page)
        try:
            output_ceiling = effective_structured_output_token_ceiling(schema)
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

    # A row authored under the wrong worksheet column does not get to ask
    # the same model to justify a state-copy hook it was never authorized to
    # create. Only positively grounded source obligations need row-level
    # review. Batching remains unbounded for legitimately many obligations.
    pending = tuple(
        item["row_index"] for item in source_input
        if source_intents[item["source_requirement_id"]] != "not_a_state_transfer"
    )
    for offset in range(0, len(pending), 8):
        evaluate_page(pending[offset:offset + 8])

    kept = []
    rejected = []
    for index, row in enumerate(rows):
        classification = decisions[index]
        owner = source_input[index]["source_requirement_id"]
        source_intent = source_intents[owner]
        if (source_intent != "not_a_state_transfer"
                and classification != source_intent):
            raise ValueError(
                "PERSISTENCE_TRANSFER_SOURCE_ROW_MISMATCH: "
                f"source-backed owner-transfer class {source_intent!r} "
                f"does not match authored row {index} class {classification!r}; "
                "neither the source obligation nor the runtime hook may be "
                "silently reinterpreted or discarded"
            )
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
            selected_names = _choose_respawn_transfer_state_names(
                router,
                request=source_input[index],
                state_rows=tuple(state_rows),
            )
            record = deepcopy(dict(row))
            record["transfer_state_names"] = list(selected_names)
            record["transfer_binding_receipt"] = _binding_receipt(
                record,
                source_input[index]["source_requirement"],
                tuple(state_rows),
                original_source_excerpt=source_input[index][
                    "original_source_excerpt"
                ],
            )
            kept.append(record)
            continue
        kept.append(deepcopy(row))
    spec["transfers"] = kept
    return updated, rejected


def refresh_respawn_transfer_bindings(
    router: Any,
    sections: Mapping[str, Any],
    request_scope: Mapping[str, Any],
) -> dict[str, Any]:
    """Rebind native transfer membership after late behavior-state expansion.

    Behavior planning can add canonical scalar variables after typed authoring.
    Keeping the old transfer key list would silently omit state explicitly
    requested to survive respawn. This is not a new gameplay feature: it is
    a fresh binding of the unchanged source obligation to the new state table.
    """
    updated = deepcopy(dict(sections))
    persistence = updated.get("persistence", {})
    spec = persistence.get("specification", {}) if isinstance(persistence, Mapping) else {}
    transfers = spec.get("transfers", ()) if isinstance(spec, Mapping) else ()
    if not transfers:
        return updated
    sources = _source_requirements(request_scope)
    original_excerpts = _original_source_excerpts(request_scope)
    original = str(request_scope.get("requested_prompt") or "").strip()
    state_rows = tuple(
        updated.get("state_model", {}).get("specification", {}).get("variables", ())
    )
    for index, row in enumerate(transfers):
        if not isinstance(row, Mapping):
            raise ValueError(f"PERSISTENCE_TRANSFER_ROW_INVALID: {index}")
        event = str(row.get("event") or "").strip().casefold()
        if event not in _NATIVE_PLAYER_RESPAWN_EVENTS:
            raise ValueError(
                "PERSISTENCE_TRANSFER_BACKEND_UNSUPPORTED: "
                f"cannot rebind non-respawn state at row {index}"
            )
        if not row.get("transfer_state_names"):
            raise ValueError(
                "PERSISTENCE_TRANSFER_UNVERIFIED_ORIGINAL_BINDING: "
                f"row {index} has no prior host-verified transfer membership"
            )
        owner = row.get("source_requirement_id")
        if sources:
            if not isinstance(owner, str) or owner not in sources:
                raise ValueError(
                    f"PERSISTENCE_TRANSFER_SOURCE_UNBOUND: {index}"
                )
            statement = sources[owner]
        else:
            if owner is not None or not original:
                raise ValueError(
                    f"PERSISTENCE_TRANSFER_SOURCE_UNRESOLVED: {index}"
                )
            statement = original
        chosen = _choose_respawn_transfer_state_names(
            router,
            request={
                "source_requirement": statement,
                "authored_record": row,
            },
            state_rows=state_rows,
        )
        row["transfer_state_names"] = list(chosen)
        row["transfer_binding_receipt"] = _binding_receipt(
            row, statement, state_rows,
            original_source_excerpt=original_excerpts.get(owner, ""),
        )
    return updated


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
