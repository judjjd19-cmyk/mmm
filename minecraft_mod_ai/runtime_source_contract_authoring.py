"""Select one executable source producer contract before authoring any values.

An untyped missing runtime read cannot be satisfied by asking a small model
to choose an arbitrary JSON root. The owner first identifies the producer
class and its Java ABI using exact source-owned records and inspected callback
capabilities. This is feature-neutral; it never matches special gameplay
identifiers or fabricates a native game API.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence

_SOURCE_FORMATS = {
    "immutable_map": "java.util.Map",
    "immutable_list": "java.util.List",
    "immutable_set": "java.util.Set",
    "immutable_string": "java.lang.String",
    "immutable_integer": "long",
    "immutable_number": "double",
    "immutable_boolean": "boolean",
    "cyclic_tick_schedule": "java.util.Map",
    "live_derived": None,
}

def choose_untyped_source_contract(
    router, *, behavior: Mapping, source_name: str,
    source_records: Sequence[Mapping], has_live_api: bool,
) -> dict | None:
    """Choose an explicit ABI from the original source obligation.

    A worksheet-owned data record strengthens source evidence, but it is not
    mandatory: an original gameplay requirement can need a new unbound
    read-only value without its own authored resource record. In both cases
    the Java ABI must be decided BEFORE any data pages are generated. A
    missing data record never permits a second arbitrary scalar-root choice.
    """
    owner = str(behavior.get("requirement_id") or "")
    if not owner or not source_name:
        return None
    owned = sorted([
        {"record_ref": entry["record_ref"], "record": dict(entry["record"])}
        for entry in source_records
        if isinstance(entry, Mapping)
        and isinstance(entry.get("record_ref"), str)
        and entry["record_ref"].startswith("resources_and_ui.data_resources[")
        and isinstance(entry.get("record"), Mapping)
        and entry["record"].get("source_requirement_id") == owner
    ], key=lambda entry: (
        entry["record_ref"],
        json.dumps(entry["record"], ensure_ascii=False, sort_keys=True, default=str),
    ))
    # A registry is a keyed collection, not an unconstrained string literal.
    # Never infer a Map solely because a record shares a source owner: the
    # model must select a concrete producer format and the host checks it.
    registry_owned = any(str(entry["record"].get("kind") or "").casefold()
                         in {"registry", "mapping", "table"}
                         for entry in owned)
    available = [
        "immutable_map", "immutable_list", "immutable_set",
        "cyclic_tick_schedule",
    ]
    # Do not offer a live producer when the target callback has no verified
    # semantically admissible getter. A model selection cannot invent a
    # previously absent ABI.
    if has_live_api:
        available.append("live_derived")
    if not registry_owned:
        available += [
            "immutable_string", "immutable_integer",
            "immutable_number", "immutable_boolean",
        ]
    schema = {
        "type": "object",
        "properties": {"producer_format": {
            "type": "string", "enum": available,
        }},
        "required": ["producer_format"], "additionalProperties": False,
    }
    from .fixed_template_generation import _validate_native_arguments

    task = {
        "original_request_excerpt": behavior.get("source_quote"),
        "missing_runtime_value": source_name,
        "same_requirement_source_records": owned,
        "inspected_live_source_available": bool(has_live_api),
        "valid_producer_formats": available,
    }
    identity = hashlib.sha256(json.dumps(
        [owner, source_name, behavior.get("source_quote"), owned],
        sort_keys=True, ensure_ascii=False, default=str,
    ).encode("utf-8")).hexdigest()[:20]
    from .source_owner_inference_cache import infer_shared_source_owner

    def author_contract():
        # Validate before publishing to the per-source cache. An invalid
        # decoder response must not poison other consumers or checkpoint
        # replay as if it were a committed source contract.
        return _validate_native_arguments(router.generate_structured_data(
            "coder", [
            {"role": "system", "content": (
                "Select a complete EXECUTABLE data producer contract for the "
                "original requirement before generating any value nodes. "
                "A periodic in-game clock boundary policy uses "
                "cyclic_tick_schedule; it requires an inspected live long "
                "clock as a separate source dependency. An immutable_* "
                "choice creates original, unverified design data that will "
                "NOT update from world events. live_derived needs real "
                "inspected runtime getters. Do not turn changing world "
                "state into a constant, or treat a date string as a cycle "
                "of game ticks. Select a format justified by the original "
                "requested behavior and the owned resource contract."
            )},
            {"role": "user", "content": json.dumps(
                task, ensure_ascii=False, sort_keys=True, default=str)},
        ],
            data_name="runtime_source_producer_contract_" + identity,
            parameters=schema,
        ), schema)

    response = infer_shared_source_owner(
        router, "original-source-producer-format", identity,
        author_contract,
    )
    # On another consumer the inspected live ABI may differ; a cached
    # live_derived format cannot be silently converted to static design data
    # or assumed executable on an unrelated event.
    selected = _validate_native_arguments(response, schema)["producer_format"]
    return {
        "format": selected,
        "java_type": _SOURCE_FORMATS[selected],
        "source_requirement_id": owner,
        "source_records": owned,
        "source_contract_verified": False,
    }
