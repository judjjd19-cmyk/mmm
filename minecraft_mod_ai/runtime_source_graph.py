"""Evidence-first, host-owned dependency selection for runtime value producers.

No model decision may turn a missing value producer into a static constant.
Candidate members come from the actual inspected JVM index and callback ABI.
Unresolved consumers carry a stable source-work edge, not a made-up value.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from copy import deepcopy
from typing import Any


class RuntimeSourceWorkRequired(ValueError):
    """A concrete producer job must materialize before its consumer can run."""

    def __init__(self, graph: dict[str, Any]):
        self.graph = graph
        super().__init__(
            "SOURCE_RUNTIME_PRODUCER_WORK_REQUIRED: "
            + json.dumps(graph, sort_keys=True, ensure_ascii=False)
        )


def _receiver_owners(kind: str, symbols: Mapping) -> set[str]:
    owners: set[str] = set()
    pending = [kind]
    while pending:
        name = pending.pop()
        if name in owners:
            continue
        owners.add(name)
        entry = symbols.get(name)
        if isinstance(entry, Mapping):
            pending.extend(x for x in (
                entry.get("superclass"), *(entry.get("interfaces") or ()))
                if isinstance(x, str) and x)
    return owners


def exact_inspected_runtime_read(
    source_name: str, callback_params: Sequence[Mapping],
    symbols: Mapping, required_java_type: str | None = None,
    *, binding: Mapping | None = None,
) -> dict | None:
    """Derive a zero-argument Java expression, only from a unique verified ABI.

    No textual guess, method suffix synthesis, constant or model-selected API.
    Ambiguous receiver/member choices are pending source work, not arbitrary
    "first candidate" selection.
    """
    if not isinstance(symbols, Mapping) or not symbols:
        return None
    from .host_rule_provenance import _actual_observer_candidates
    from .source_runtime_values import _live_value

    params = [
        row for row in callback_params
        if isinstance(row, Mapping)
        and isinstance(row.get("name"), str)
        and isinstance(row.get("type"), str)
        and re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", row["name"])
    ]
    observed = _actual_observer_candidates(
        source_name, symbols, [row["type"] for row in params])
    pinned = binding.get("verified_symbol_ref") if isinstance(binding, Mapping) else None
    if pinned is not None:
        if not isinstance(pinned, str) or pinned not in observed:
            return None
        observed = [pinned]
    options: dict[tuple[str, str], dict] = {}
    for key in observed:
        member = symbols.get(key)
        if not isinstance(member, Mapping):
            continue
        name = member.get("name")
        owner = member.get("owner")
        if (not isinstance(name, str)
                or re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", name) is None
                or not isinstance(owner, str)):
            continue
        for param in params:
            if owner not in _receiver_owners(param["type"], symbols):
                continue
            expr = param["name"] + "." + name + "()"
            try:
                plan = _live_value(
                    expr, source_name, params, symbols, required_java_type)
            except ValueError:
                continue
            options[(expr, str(plan["java_type"]))] = {
                **plan, "source_symbol_ref": key,
            }
    return next(iter(options.values())) if len(options) == 1 else None


def exact_materialized_static_read(
    source_name: str, callback_params: Sequence[Mapping],
    symbols: Mapping, required_java_type: str | None = None,
) -> dict | None:
    """Bind an exact public static method on an admitted materialized class.

    The checked source owner and its byte identity must already exist in the
    symbol index. Match the whole semantic getter name, its complete Java
    argument signature and return type. A 9B model never chooses an invented
    static accessor. Any ambiguity remains source work.
    """
    from .host_rule_provenance import (
        _canonical_words, materialized_type_evidence,
    )
    candidates: dict[tuple[str, str], dict] = {}
    if not isinstance(symbols, Mapping):
        return None
    expected = _canonical_words(source_name)
    if not expected:
        return None
    params = [
        row for row in callback_params
        if isinstance(row, Mapping)
        and isinstance(row.get("name"), str)
        and isinstance(row.get("type"), str)
        and re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", row["name"])
    ]
    for member_ref, row in symbols.items():
        if not isinstance(row, Mapping) or row.get("kind") != "METHOD":
            continue
        name, owner = row.get("name"), row.get("owner")
        if (not isinstance(name, str) or not isinstance(owner, str)
                or not re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", name)
                or not re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$.]*", owner)):
            continue
        prefix = next((p for p in ("get", "read", "is", "has")
                       if name.startswith(p) and len(name) > len(p)
                       and name[len(p)].isupper()), None)
        if prefix is None or _canonical_words(name[len(prefix):]) != expected:
            continue
        access = int(row.get("access") or 0)
        if not (access & 1) or not (
                row.get("static") is True or bool(access & 8)):
            continue
        if row.get("throws"):
            continue
        result_type = row.get("return_type")
        if (not isinstance(result_type, str) or result_type == "void"
                or required_java_type is not None
                and result_type != required_java_type):
            continue
        if not materialized_type_evidence(symbols.get(owner, {})):
            continue
        declared = row.get("parameters") or []
        if not isinstance(declared, (list, tuple)):
            continue
        if len(declared) == 0:
            matched_params = [()]
        elif len(declared) == 1 and isinstance(declared[0], str):
            matched_params = [(param["name"],) for param in params
                              if param["type"] == declared[0]]
        else:
            continue
        for match in matched_params:
            expression = owner + "." + name + "(" + ", ".join(match) + ")"
            candidates[(expression, result_type)] = {
                "java_type": result_type,
                "expression": expression,
                "provenance": "checked_materialized_static_member_unverified",
                "key_types": {}, "item_types": [],
                "source_symbol_ref": str(member_ref),
            }
    return next(iter(candidates.values())) if len(candidates) == 1 else None


def unique_inspected_runtime_read(
    source_name: str, callback_params: Sequence[Mapping], symbols: Mapping,
    required_java_type: str | None = None, *, binding: Mapping | None = None,
) -> dict | None:
    """Unify verified callback and materialized-source routes, rejecting ties."""
    instance = exact_inspected_runtime_read(
        source_name, callback_params, symbols, required_java_type,
        binding=binding)
    static = exact_materialized_static_read(
        source_name, callback_params, symbols, required_java_type)
    # An explicitly pinned method must never be replaced by another getter.
    pinned = binding.get("verified_symbol_ref") if isinstance(binding, Mapping) else None
    if pinned is not None:
        options = [row for row in (instance, static)
                   if row is not None and row.get("source_symbol_ref") == pinned]
    else:
        options = [row for row in (instance, static) if row is not None]
    return options[0] if len(options) == 1 else None


def pending_runtime_source_work(
    behavior: Mapping, source_name: str, *,
    required_java_type: str | None, binding: Mapping | None,
    inspected_callback: Sequence[Mapping],
    source_record_refs: Sequence[str],
) -> dict[str, Any]:
    """Make a stable, source-neutral prerequisite graph for missing data."""
    behavior_id = str(behavior.get("behavior_id") or "").strip()
    if not behavior_id or not isinstance(source_name, str) or not source_name.strip():
        raise ValueError("SOURCE_RUNTIME_WORK_IDENTITY_REQUIRED")
    from .feature_source_work_graph import _id

    hook_id = _id("occurrence_hook", behavior_id)
    producer_id = _id("runtime_producer", behavior_id, source_name)
    consumer_id = _id("runtime_consumer", behavior_id, source_name)
    original = str(behavior.get("source_quote") or "").strip()
    return {
        "schema_version": "mmm/runtime-source-work-v1",
        "behavior_id": behavior_id,
        "source_name": source_name,
        "required_java_type": required_java_type,
        "original_source_quote": original,
        "source_requirement_id": behavior.get("requirement_id"),
        "available_source_record_refs": sorted(set(
            value for value in source_record_refs if isinstance(value, str))),
        "inspected_receiver_types": [
            str(row.get("type")) for row in inspected_callback
            if isinstance(row, Mapping) and row.get("type")
        ],
        "binding": deepcopy(dict(binding)) if isinstance(binding, Mapping) else None,
        "tasks": [
            {"id": hook_id, "kind": "occurrence_hook", "depends_on": [],
             "status": "prerequisite"},
            {"id": producer_id, "kind": "runtime_producer",
             "depends_on": [hook_id], "status": "source_work_required"},
            {"id": consumer_id, "kind": "runtime_consumer",
             "depends_on": [producer_id], "status": "blocked"},
        ],
        "runtime_verified": False,
    }
