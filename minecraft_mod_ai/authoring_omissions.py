"""Fail individual independent authoring units without falsely certifying a mod.

Omissions are host receipts, not substitutes for a producer or source coverage.
They never grant authority to publish malformed data or suppress integrity,
hardware, toolchain, cancellation, or filesystem errors.
"""
from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
import hashlib
import json
import re

KEY = "_authoring_omissions"
VERSION = "mmm/authoring-omission-v1"


def _digest(value):
    return hashlib.sha256(json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")).hexdigest()


def recoverable_independent_authoring_error(exc):
    """Only established authoring/decoder failures can omit an independent unit.

    A connection loss, missing system capacity, integrity violation, or
    arbitrary exception is not an authored-content rejection.
    """
    from .content_design_graph import SlotFillError
    from .recipe_source_contract import TransferContractRejected
    from .structured_output import StructuredOutputValidationError
    from .model_adapters.base import ModelBackendError
    from .llama_completion_liveness_contract import (
        is_degenerate_decode_error, LlamaSemanticProgressTimeout,
    )
    from .llama_finish_reason_contract import LlamaCompletionBoundaryError, OUTPUT_EXHAUSTED
    from .model_adapters.llama_cpp_adapter import MissingStructuredFinalError

    if isinstance(exc, TransferContractRejected):
        # A corrupt persisted receipt is not a bad fresh model candidate.
        return str(exc).split(":", 1)[0] not in {
            "SOURCE_TRANSFER_RECEIPT_INVALID", "SOURCE_TRANSFER_RECEIPT_DRIFT",
        }
    if isinstance(exc, SlotFillError):
        return not str(exc).startswith("CONTENT_RESOURCE_SOURCE_IDENTITY_CONFLICT:")
    if isinstance(exc, StructuredOutputValidationError):
        return True
    from jsonschema.exceptions import ValidationError
    # Only a model decoder that actually exhausted its scoped correction
    # may classify an otherwise generic parser/semantic error as authoring.
    # A JSON syntax error reading a persisted file has no such receipt.
    if isinstance(exc, (ValueError, ValidationError)) and getattr(exc, "repair_attempts", 0) == 1:
        return True
    if not isinstance(exc, ModelBackendError):
        return False
    if is_degenerate_decode_error(exc):
        return True
    visited = set()
    cause = exc
    while isinstance(cause, BaseException) and id(cause) not in visited:
        visited.add(id(cause))
        if isinstance(cause, (MissingStructuredFinalError, LlamaSemanticProgressTimeout)):
            return True
        if isinstance(cause, LlamaCompletionBoundaryError) and cause.kind == OUTPUT_EXHAUSTED:
            return True
        cause = getattr(cause, "cause", None) or cause.__cause__ or cause.__context__
    return False


def make_authoring_omission(source_ref, source_requirement_id, source_record, exc):
    # Preserve the exact source, not model-produced candidate contents or a
    # truncated exception value that could masquerade as accepted evidence.
    record = deepcopy(dict(source_record))
    first = str(exc).split(":", 1)[0]
    code = first if re.fullmatch(r"[A-Z][A-Z0-9_]+", first) else type(exc).__name__
    receipt = {
        "schema_version": VERSION,
        "status": "OMITTED_AFTER_AUTHORING_FAILURE",
        "source_ref": str(source_ref),
        "source_requirement_id": str(source_requirement_id or ""),
        "source_record": record,
        "source_record_sha256": _digest(record),
        "failure_type": type(exc).__name__,
        "failure_code": code,
        "repair_attempts": max(0, int(getattr(exc, "repair_attempts", 0) or 0)),
        "implemented": False,
    }
    receipt["receipt_sha256"] = _digest(receipt)
    return receipt


def note_authoring_omission(omissions, source_ref, source_requirement_id, source_record, exc):
    receipt = make_authoring_omission(source_ref, source_requirement_id, source_record, exc)
    omissions.append(receipt)
    print("INDEPENDENT_AUTHORING_UNIT_OMITTED: " + json.dumps({
        "source_ref": receipt["source_ref"], "source_record_sha256": receipt["source_record_sha256"],
        "failure_code": receipt["failure_code"], "implemented": False,
    }, ensure_ascii=False), flush=True)
    return receipt


def _validated_receipts(content_design):
    if not isinstance(content_design, Mapping):
        return []
    rows = content_design.get(KEY, [])
    if not isinstance(rows, list):
        raise ValueError("AUTHORING_OMISSION_LEDGER_INVALID")
    seen = set()
    result = []
    for row in rows:
        if not isinstance(row, Mapping):
            raise ValueError("AUTHORING_OMISSION_RECEIPT_INVALID")
        record = row.get("source_record")
        identity = (row.get("source_ref"), row.get("source_record_sha256"))
        if (row.get("schema_version") != VERSION
                or row.get("status") != "OMITTED_AFTER_AUTHORING_FAILURE"
                or row.get("implemented") is not False
                or not isinstance(record, Mapping)
                or row.get("source_record_sha256") != _digest(record)
                or row.get("receipt_sha256") != _digest({
                    k: v for k, v in row.items() if k != "receipt_sha256"
                })
                or not isinstance(identity[0], str) or not identity[0]
                or identity in seen):
            raise ValueError("AUTHORING_OMISSION_RECEIPT_DRIFT")
        seen.add(identity)
        result.append(deepcopy(dict(row)))
    return result


def needs_authoring_retry(content_design):
    """A partial snapshot is never a completed content cache."""
    return bool(_validated_receipts(content_design))


def omitted_data_resource_refs(plan):
    """Authenticate omission receipts against exact, unmodified source rows.

    A receipt is deliberately not an implementation or a coverage claim. Its
    source and owner must still be present at the canonical worksheet index.
    No generated text, wildcard, or similarly named row can replace them.
    """
    from .authored_structured_design import active_concern_records

    rows = active_concern_records(plan.structured_sections, "resources_and_ui").get(
        "data_resources", ())
    refs = set()
    for receipt in _validated_receipts(plan.content_design):
        ref = receipt["source_ref"]
        match = re.fullmatch(r"resources_and_ui\.data_resources\[(0|[1-9][0-9]*)\]", ref)
        if not match:
            continue
        index = int(match.group(1))
        if (index >= len(rows) or not isinstance(rows[index], Mapping)
                or _digest(dict(rows[index])) != receipt["source_record_sha256"]
                or str(rows[index].get("source_requirement_id") or "") != receipt["source_requirement_id"]
                or ref in refs):
            raise ValueError("AUTHORING_OMISSION_SOURCE_DRIFT: " + ref)
        refs.add(ref)
    return frozenset(refs)


def authoring_omission_evidence(game_design):
    authored = game_design.get("authored_plan", {}) if isinstance(game_design, Mapping) else {}
    content = authored.get("content_design", {}) if isinstance(authored, Mapping) else {}
    receipts = _validated_receipts(content)
    gates = [
        f'authoring:{row["source_ref"]}:{row["source_record_sha256"][:12]}'
        for row in receipts
    ]
    return receipts, gates
