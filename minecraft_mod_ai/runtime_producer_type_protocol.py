"""Bounded, source-grounded Java value types for source-owned runtime producers."""
from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any


_VALUE_TYPES = (
    "boolean", "byte", "short", "int", "long", "float", "double",
    "String", "java.util.UUID",
    "java.util.List<String>", "java.util.List<Integer>",
    "java.util.List<Long>", "java.util.List<Double>",
    "java.util.Set<String>",
    "java.util.Map<String, String>", "java.util.Map<String, Integer>",
    "java.util.Map<String, Long>", "java.util.Map<String, Double>",
    "java.util.Map<String, Boolean>", "java.util.Map<String, Object>",
    "java.util.Map<String, java.util.List<String>>",
    "java.util.Map<String, java.util.List<Long>>",
    "java.util.List<java.util.Map<String, Object>>",
)
_SOURCE_NAME = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*(?:\.[A-Za-z_$][A-Za-z0-9_$]*)+$")


def _words(value: str) -> set[str]:
    return {word for word in re.findall(r"[a-z0-9]+", value.lower()) if len(word) > 2}


def _source_evidence(messages: Sequence[Mapping[str, str]], name: str) -> dict[str, Any]:
    """Project relevant owned records; preserve complete materialized source APIs."""
    original: Mapping[str, Any] = {}
    for message in messages:
        if message.get("role") != "user":
            continue
        try:
            parsed = json.loads(message.get("content", ""))
        except (ValueError, TypeError):
            continue
        if isinstance(parsed, dict) and isinstance(parsed.get("assigned_behaviors"), list):
            original = parsed
            break
    ranked = []
    for row in original.get("owned_runtime_records") or ():
        if not isinstance(row, Mapping) or not isinstance(row.get("record"), Mapping):
            continue
        record = dict(row["record"])
        names = " ".join(str(record.get(key) or "") for key in
                         ("name", "type", "unit", "input", "output", "operation"))
        score = len(_words(name) & _words(names))
        if not score:
            score = len(_words(name) & _words(json.dumps(record, ensure_ascii=False)))
        if score:
            ranked.append((score, str(row.get("record_ref") or ""), record))
    ranked.sort(key=lambda entry: (-entry[0], entry[1]))
    apis = original.get("materialized_prerequisite_api")
    return {
        "relevant_original_records": [
            {"record_ref": ref, "record": record}
            for _, ref, record in ranked[:14]
        ],
        "materialized_prerequisite_api": [
            row for row in (apis if isinstance(apis, list) else [])
            if isinstance(row, Mapping)
        ],
    }


def observer_type_request(
    *, unit: Mapping[str, Any], behavior: Mapping[str, Any],
    source_work: Mapping[str, Any], original_messages: Sequence[Mapping[str, str]],
    host_state_access: Sequence[Mapping[str, Any]] = (),
) -> tuple[list[dict[str, str]], dict[str, Any]]:
    """Choose a non-void value type; the callback's own return is irrelevant."""
    evidence = _source_evidence(original_messages, str(unit["host_observer_name"]))
    candidates = list(_VALUE_TYPES)
    for source in evidence["materialized_prerequisite_api"]:
        for declaration in source.get("types") or ():
            if isinstance(declaration, Mapping):
                owner = declaration.get("owner")
                if isinstance(owner, str) and _SOURCE_NAME.fullmatch(owner):
                    if owner not in candidates:
                        candidates.append(owner)
    callback = unit["verified_event_callback"]
    context = {
        "observation": unit["host_observer_name"],
        "producer_method": unit["name"],
        "original_behavior": dict(behavior),
        "selected_event_id": callback.get("event_id"),
        "callback_receiver_types": callback.get("parameters") or (),
        "source_work": dict(source_work),
        "relevant_original_records": evidence["relevant_original_records"],
        "verified_state_access": list(host_state_access),
        "declared_custom_types": [name for name in candidates if name not in _VALUE_TYPES],
        "instruction": (
            "Select the Java type of the required observation's actual value, "
            "not the event callback result. Do not turn maps, timelines or "
            "other structured values into booleans or invent Java classes. "
            "A selected type does not itself establish a source implementation."
        ),
    }
    schema = {"type": "object",
              "properties": {"value_type": {"type": "string", "enum": candidates}},
              "required": ["value_type"], "additionalProperties": False}
    return [
        {"role": "system", "content": (
            "Choose a source-grounded Java runtime VALUE type. Event callbacks "
            "may return void, but observers return their actual data. Use only "
            "the allowed types and the original behavior and source records."
        )},
        {"role": "user", "content": json.dumps(context, ensure_ascii=False, default=str)},
    ], schema


def observer_body_source_messages(
    *, unit: Mapping[str, Any], behavior: Mapping[str, Any],
    source_work: Mapping[str, Any], original_messages: Sequence[Mapping[str, str]],
    host_state_access: Sequence[Mapping[str, Any]] = (),
) -> list[dict[str, str]]:
    """Give the body writer its original obligations and checked source APIs."""
    evidence = _source_evidence(original_messages, str(unit["host_observer_name"]))
    return [
        {"role": "system", "content": (
            "Implement only the fixed-signature runtime observation producer. "
            "Use real callback receivers and materialized APIs. Preserve the "
            "original observation semantics; no placeholders or invented APIs."
        )},
        {"role": "user", "content": json.dumps({
            "observation": unit["host_observer_name"],
            "producer_method": unit["name"],
            "original_behavior": dict(behavior),
            "verified_event_callback": dict(unit["verified_event_callback"]),
            "source_work": dict(source_work),
            "verified_state_access": list(host_state_access),
            **evidence,
        }, ensure_ascii=False, default=str)},
    ]
