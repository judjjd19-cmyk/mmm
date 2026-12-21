"""Executable design-time producer for a missing read-only value.

This backend is *not* a source inspection result. It creates finite, typed,
unverified GAME DESIGN DATA, owned by an exact original requirement. It is
eligible only when the host has already classified a value as a provisional
read-only source (no canonical state writer, native runtime owner, or pinned
live symbol). A registry, texture, world save or live object cannot be replaced
with this data producer. Every byte and the resulting Java expression are
re-derived and checked on checkpoint replay.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Any


_DATA_SCHEMA = "mmm/host-authored-design-data-v1"
_TYPE_TO_ROOT = {
    "java.util.Map": "map",
    "java.util.List": "list",
    # A Set is represented as an ordered JSON list during design authoring.
    # The host, never the model, converts it into an immutable Java Set.
    "java.util.Set": "list",
    "java.lang.String": "string",
    "long": "integer",
    "double": "number",
    "boolean": "boolean",
}


def _json(data: Any) -> str:
    return json.dumps(
        data, ensure_ascii=False, sort_keys=True, allow_nan=False,
        separators=(",", ":"),
    )


def _sha(data: Any) -> str:
    return hashlib.sha256(_json(data).encode("utf-8")).hexdigest()


def _owned_data_records(
    source_records: Sequence[Mapping[str, Any]], requirement: str,
) -> list[dict[str, Any]]:
    """Canonicalize actual same-owner source evidence before authoring/replay."""
    from .item_registration_data import with_registration
    accepted = [
        with_registration({"record_ref": entry.get("record_ref"), "record": dict(entry["record"])},
                          source_records)
        for entry in source_records
        if isinstance(entry, Mapping)
        and isinstance(entry.get("record"), Mapping)
        and (entry.get("record") or {}).get("source_requirement_id")
            == requirement
        and str(entry.get("record_ref") or "").startswith(
            "resources_and_ui.data_resources[")
    ]
    return sorted(accepted, key=_json)


def _compile_typed_design_value(value, source_name, required_java_type, *, task=None):
    """Produce exactly the declared Java type from validated source-owned data."""
    from .source_runtime_values import _configuration_value, _java_literal, _java_type

    if required_java_type != "java.util.Set":
        return _configuration_value(
            _json(value), source_name, required_java_type, task=task,
        )
    if not isinstance(value, list):
        raise ValueError("DESIGN_DATA_SET_REQUIRES_LIST")
    from .source_runtime_values import _reject_configuration_prompt_echo

    _reject_configuration_prompt_echo(value, task or {})
    canonical_values = []
    for member in value:
        if type(member) not in {str, int, float, bool}:
            raise ValueError("DESIGN_DATA_SET_SCALAR_REQUIRED")
        # A Set.of(null) or nested unhashable collection cannot be a runtime
        # value; unique checks are based on serialized values and types.
        canonical_values.append(_json([type(member).__name__, member]))
    if len(canonical_values) != len(set(canonical_values)):
        raise ValueError("DESIGN_DATA_SET_DUPLICATE_ELEMENTS")
    return {
        "java_type": "java.util.Set",
        "expression": "java.util.Set.of(" +
            ", ".join(_java_literal(member) for member in value) + ")",
        "provenance": "model_authored_configuration_unverified",
        "key_types": {},
        "item_types": [_java_type(member) for member in value],
    }


def _root_for_type(router, context, required_java_type, identity: str) -> str:
    forced = _TYPE_TO_ROOT.get(required_java_type)
    if forced is not None:
        return forced
    if required_java_type is not None:
        raise ValueError("DESIGN_DATA_REQUIRED_TYPE_UNSUPPORTED: " + str(
            required_java_type))
    # Only a TYPE decision, not an invented Java identifier or serializer.
    schema = {
        "type": "object",
        "properties": {
            "root_kind": {
                "type": "string",
                "enum": list(_TYPE_TO_ROOT.values()),
            },
        },
        "required": ["root_kind"], "additionalProperties": False,
    }
    decision = router.generate_structured_data(
        "coder", [
            {"role": "system", "content": (
                "Choose one host-owned JSON data type for the explicitly "
                "unbound READ-ONLY design value. Do not invent a native or "
                "runtime observation. The host generates all Java code."
            )},
            {"role": "user", "content": _json(context)},
        ],
        data_name="design_data_root_kind_" + identity,
        parameters=schema,
    )
    from .fixed_template_generation import _validate_native_arguments
    value = _validate_native_arguments(decision, schema)
    return value["root_kind"]


def _exact_records(source_records, requirement, source_name):
    candidates = _owned_data_records(source_records, requirement)
    from .runtime_data_record_views import direct_record_view, owned_record_reference
    direct_ref = owned_record_reference(source_name, candidates, requirement)
    if direct_ref is not None:
        candidates = [row for row in candidates if direct_record_view(
            source_name, row["record"], row["record_ref"]) is not None]
        if len(candidates) != 1:
            raise ValueError("DESIGN_DATA_EXACT_RECORD_REFERENCE_UNRESOLVED")
    return direct_ref, candidates


def _keyed_data(record):
    from .item_registration_data import item_kind
    from .runtime_data_record_views import keyed_record
    return keyed_record(record) or bool(item_kind(record))


def _collect_new_data(delegate, messages, identity, root, direct_ref, record):
    from .source_platform_data_compiler import _collect_source_data_pages, _host_pointer

    if direct_ref is not None and root == "map" and _keyed_data(record):
        from .fixed_template_generation import _validate_native_arguments
        from .registry_record_batch import collect_registry_entries
        return collect_registry_entries(
            delegate, messages, identity, _host_pointer, _validate_native_arguments)
    return _collect_source_data_pages(
        delegate, messages, "design_data_nodes_" + identity, fixed_root_kind=root)


def _registered_ids(prerequisite_api):
    from .registry_collection_state import registered_identifiers
    return sorted({key for key in registered_identifiers(prerequisite_api).values() if key})


def produce_requirement_design_data(
    router, *,
    behavior: Mapping[str, Any],
    source_name: str,
    required_java_type: str | None,
    source_records: Sequence[Mapping[str, Any]], prerequisite_api=(),
) -> dict[str, Any]:
    """Actually generate a typed Java value; no inferred external source fact.

    This is an explicit, NEW gameplay design decision. Both identity and the
    original request text survive compilation and replay, so model output
    cannot later be relabeled as a verified Minecraft runtime observation.
    """
    from .source_platform_data_compiler import (
        _collect_source_data_pages, _source_data_from_nodes,
    )
    requirement = str(behavior.get("requirement_id") or "").strip()
    behavior_id = str(behavior.get("behavior_id") or "").strip()
    quote = str(behavior.get("source_quote") or "").strip()
    if not (requirement and behavior_id and quote and source_name
            and isinstance(source_name, str)):
        raise ValueError("DESIGN_DATA_EXACT_SOURCE_REQUIREMENT_REQUIRED")
    if source_name not in (behavior.get("runtime_state_reads") or ()):
        raise ValueError("DESIGN_DATA_UNDECLARED_VALUE")
    if source_name in (behavior.get("runtime_state_writes") or ()):
        raise ValueError("DESIGN_DATA_WRITABLE_VALUE_FORBIDDEN")
    if not callable(getattr(router, "generate_structured_data", None)):
        raise ValueError("DESIGN_DATA_AUTHOR_TRANSPORT_UNAVAILABLE")
    direct_ref, candidates = _exact_records(source_records, requirement, source_name)
    ids = _registered_ids(prerequisite_api)
    context = {
        "schema": _DATA_SCHEMA,
        "original_source_quote": quote,
        "source_requirement_id": requirement,
        # All consumers of a record share the same design value.
        "missing_readonly_value": source_name,
        "required_java_type": required_java_type,
        "source_owned_data_records": candidates,
    }
    identity = hashlib.sha256(
        _json([requirement, source_name, quote,
               required_java_type, candidates, ids]).encode()
    ).hexdigest()[:20]
    from .runtime_source_authority import resolve_owned_design_data_resource
    from .runtime_data_record_views import (
        conversion_table_from_record, declared_literal_table,
        qualified_registry_view,
    )
    owned = resolve_owned_design_data_resource(behavior, source_name, None, source_records)
    if direct_ref is not None and (owned is None or owned["record_ref"] != direct_ref):
        raise ValueError("DESIGN_DATA_EXACT_RECORD_REFERENCE_UNAUTHORIZED")
    record = owned["record"] if owned is not None else {}
    literal_table = declared_literal_table(source_name, record)
    conversion_table = conversion_table_from_record(record)
    partial_table = (conversion_table if not record.get(
        "runtime_conversion_table_complete", True) else None)
    existing_table = literal_table if literal_table is not None else (
        conversion_table if partial_table is None else None)
    if partial_table is not None:
        # Do not replay the old unconstrained table-root inference.
        identity = hashlib.sha256(
            (identity + ":fixed-row-metadata-v1").encode()).hexdigest()[:20]
    # Fixed mapping identities come from the accepted record, never from
    # another root/type decision. Incomplete rows require keyed extensions.
    if partial_table is not None and required_java_type not in (None, "java.util.Map"):
        raise ValueError("DESIGN_CONVERSION_KEYED_MAP_REQUIRED")
    if (partial_table is not None or literal_table is not None
            or qualified_registry_view(source_name, record) is not None
            or (direct_ref is not None and _keyed_data(record))):
        root = "map" if required_java_type in (None, "java.util.Map") else _root_for_type(
            router, context, required_java_type, identity)
    else:
        root = ("list" if required_java_type == "java.util.List" else "map") if (
            existing_table is not None and required_java_type in (None, "java.util.Map", "java.util.List")
        ) else _root_for_type(router, context, required_java_type, identity)
    purpose = {
        "type": root,
        "request": quote,
        "source_name": source_name,
        "source_records": candidates,
        "registered_ids": ids,
        **({"fixed_conversion_rows": partial_table,
            "extension_contract": "Host assembles the fixed row addresses and input/output ports. "
                                  "Each inference authors additional properties of one row."}
           if partial_table is not None else {}),
        "contract": (
            "Produce ONLY the data's concrete values as bounded typed nodes. "
            "For map/list roots, root_text is empty; each immediate child "
            "has one literal map key (empty for a list) and a typed value. "
            "A string that contains JSON or a repeated worksheet metadata "
            "envelope is NOT data. Design values not specified by the user "
            "are tentative creative choices, never native/runtime facts. "
            "Keep any supplied canonical data identities and quantities. "
            "The host assembles immutable conversion rows separately."
        ),
    }
    messages = [
        {"role": "system", "content": (
            "Create the missing typed data for exactly ONE original, read-only "
            "game-design obligation. The host already verified the source "
            "owner and will compile it to Java. No Java or JSON-encoded text "
            "as a container value, no fabricated Minecraft APIs, no placeholder "
            "metadata. Complete all nodes of the chosen value."
        )},
        {"role": "user", "content": _json(purpose)},
    ]
    # A design-data source is ONE atomic work item even if it requires many
    # small 9B node completions. The construction journal must never publish
    # an individually valid page before the ENTIRE graph can be compiled as a
    # usable Java value. Otherwise a later invalid page permanently poisons
    # resume and repeats the original source producer failure.
    def validate_whole_tree(candidate):
        if not isinstance(candidate, Mapping) or candidate.get(
            "root_kind") != root:
            raise ValueError("DESIGN_DATA_JOURNAL_ROOT_DRIFT")
        value = _source_data_from_nodes(candidate)
        if partial_table is not None:
            from .runtime_data_record_views import extend_conversion_table
            value = extend_conversion_table(partial_table, value, record=record)
        plan = _compile_typed_design_value(
            value, source_name, required_java_type, task=context)
        return {"source_value": value, "java_plan": plan}

    def author_whole_tree(delegate):
        if partial_table is not None:
            from .source_conversion_metadata import author_conversion_metadata
            candidate = author_conversion_metadata(
                delegate, table=partial_table, record=record, source_quote=quote,
                identity=identity, collect_pages=_collect_source_data_pages,
                decode_nodes=_source_data_from_nodes)
        else:
            candidate = _collect_new_data(delegate, messages, identity, root, direct_ref, record)
        return candidate, validate_whole_tree(candidate)

    from .construction_journal import JournaledConstructionRouter
    from .source_owner_inference_cache import infer_shared_source_owner

    def publish_complete_tree():
        if isinstance(router, JournaledConstructionRouter):
            # The aggregate schema is only the journal receipt identity.
            # Individual model calls still author bounded three-node pages.
            from .source_platform_data_compiler import _SOURCE_DATA_NODE_SCHEMA
            return router.generate_validated_structured_data(
                "coder", messages,
                data_name="design_data_complete_tree_" + identity,
                parameters=_SOURCE_DATA_NODE_SCHEMA,
                validate=validate_whole_tree,
                infer=author_whole_tree,
            )
        return author_whole_tree(router)[1]

    if existing_table is not None and root in {"map", "list"} and required_java_type != "java.util.Set":
        value = (list(existing_table.values()) if root == "list" else existing_table)
        accepted = {"source_value": value, "java_plan": _compile_typed_design_value(
            value, source_name, required_java_type, task=context)}
    else:
        accepted = infer_shared_source_owner(
            router, "typed-original-data-tree", identity,
            publish_complete_tree,
        )
    value = accepted["source_value"]
    from .item_registration_data import check_catalog
    check_catalog(candidates, value, direct_ref)
    if partial_table is not None:
        from .runtime_data_record_views import extend_conversion_table
        if extend_conversion_table(partial_table, value, record=record) != value:
            raise ValueError("DESIGN_CONVERSION_CACHED_IDENTITY_DRIFT")
    plan = _compile_typed_design_value(
        value, source_name, required_java_type, task=context,
    )
    if plan != accepted["java_plan"]:
        raise ValueError("DESIGN_SHARED_DATA_HOST_COMPILATION_DRIFT")
    fact = {
        "schema": _DATA_SCHEMA,
        "source_requirement_id": requirement,
        "behavior_id": behavior_id,
        "source_name": source_name,
        "original_source_quote": quote,
        "source_records_sha256": _sha(candidates),
        "owned_source_refs": sorted(str(row["record_ref"]) for row in candidates),
        "root_kind": root,
        "source_value": value,
        "source_value_sha256": _sha(value),
        "source_value_origin": "new_unverified_game_design",
    }
    return {
        **plan,
        "provenance": "host_authored_design_data_unverified",
        "source_symbol_refs": ["design-value:" + _sha(fact)],
        "design_source_receipt": fact,
        "runtime_verified": False,
    }


def produce_requirement_cyclic_schedule(
    router, *, behavior: Mapping[str, Any], source_name: str,
    source_records: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Materialize an original cyclic design policy, never a static date string.

    The policy is not a runtime clock. Its consumer must separately bind an
    inspected long-valued game-time producer from the selected event ABI.
    """
    from .host_clock_schedule import CLOCK_SCHEDULE_SCHEMA, materialize_clock_schedule
    from .fixed_template_generation import _validate_native_arguments
    from .construction_journal import JournaledConstructionRouter

    owner = str(behavior.get("requirement_id") or "")
    behavior_id = str(behavior.get("behavior_id") or "")
    quote = str(behavior.get("source_quote") or "").strip()
    if (not owner or not behavior_id or not quote
            or source_name not in (behavior.get("runtime_state_reads") or ())
            or source_name in (behavior.get("runtime_state_writes") or ())):
        raise ValueError("CLOCK_DESIGN_ORIGINAL_READONLY_OWNER_REQUIRED")
    candidates = _owned_data_records(source_records, owner)
    # The original requirement itself may own a novel tick policy without
    # a separate worksheet resource row. Do not manufacture a resource, but
    # preserve the exact original text and the empty evidence digest.
    evidence = {
        "schema": _DATA_SCHEMA,
        "source_name": source_name,
        "original_source_quote": quote,
        # The clock policy is global to its source, not a callback-specific decision.
        "same_owner_data_records": candidates,
        "clock_dependency": "must_bind_inspected_long_runtime_clock",
    }
    identity = hashlib.sha256(_json([
        owner, source_name, quote, candidates,
        "cyclic_tick_schedule",
    ]).encode("utf-8")).hexdigest()[:20]
    messages = [
        {"role": "system", "content": (
            "Produce a complete periodic IN-GAME TICK POLICY for the original "
            "feature. cycle_ticks is the full positive duration and "
            "start_offsets are increasing offsets starting at 0, strictly "
            "inside the cycle. These are explicitly UNVERIFIED design "
            "decisions, not Gregorian dates, a farm registry, or observations "
            "from Minecraft. The host binds an actual game clock separately."
        )},
        {"role": "user", "content": _json(evidence)},
    ]

    def validate(value):
        row = _validate_native_arguments(value, CLOCK_SCHEDULE_SCHEMA)
        compiled = materialize_clock_schedule(row, "java.util.Map")
        return {"source_value": row, "java_plan": compiled}

    from .source_owner_inference_cache import infer_shared_source_owner

    def author_cycle():
        if isinstance(router, JournaledConstructionRouter):
            return router.generate_validated_structured_data(
                "coder", messages,
                data_name="design_cyclic_schedule_" + identity,
                parameters=CLOCK_SCHEDULE_SCHEMA,
                validate=validate,
            )
        return validate(router.generate_structured_data(
            "coder", messages,
            data_name="design_cyclic_schedule_" + identity,
            parameters=CLOCK_SCHEDULE_SCHEMA,
        ))

    accepted = infer_shared_source_owner(
        router, "typed-original-cyclic-policy", identity, author_cycle,
    )
    # Verify the entire policy on cache reuse as well as model publication.
    accepted = validate(accepted["source_value"])
    value, plan = accepted["source_value"], accepted["java_plan"]
    fact = {
        "schema": _DATA_SCHEMA,
        "producer_format": "cyclic_tick_schedule",
        "source_requirement_id": owner,
        "behavior_id": behavior_id,
        "source_name": source_name,
        "original_source_quote": quote,
        "source_records_sha256": _sha(candidates),
        "owned_source_refs": sorted(str(row["record_ref"]) for row in candidates),
        "root_kind": "map",
        "source_value": value,
        "source_value_sha256": _sha(value),
        "source_value_origin": "new_unverified_game_design",
    }
    return {
        **plan,
        "provenance": "host_authored_design_data_unverified",
        "source_symbol_refs": ["design-value:" + _sha(fact)],
        "design_source_receipt": fact,
        "clock_dependency": "inspected_game_clock_required",
        "runtime_verified": False,
    }


def rebind_requirement_design_data(plan, *, behavior, source_name, source_records):
    """Bind an accepted owner value to another read of the same requirement."""
    fact = plan["design_source_receipt"]
    requirement = str(behavior.get("requirement_id") or "")
    old_name = fact["source_name"]
    verify_design_source_receipt(
        plan, behavior_id=fact["behavior_id"], source_name=old_name,
        source_requirement_id=requirement, original_source_quote=fact["original_source_quote"],
        source_records=source_records,
    )
    if old_name != source_name:
        from .runtime_source_authority import resolve_owned_design_data_resource
        from .runtime_data_record_views import data_record_view
        owned = resolve_owned_design_data_resource(behavior, source_name, None, source_records)
        if (owned is None or owned["record_ref"] not in fact["owned_source_refs"]
                or data_record_view(source_name, owned["record"], owned["record_ref"]) is None
                or data_record_view(source_name, owned["record"], owned["record_ref"])
                   != data_record_view(old_name, owned["record"], owned["record_ref"])):
            raise ValueError("DESIGN_DATA_ALIAS_OWNER_DRIFT")
    rebound = {
        **fact,
        "source_name": source_name,
        "behavior_id": str(behavior["behavior_id"]),
        "original_source_quote": str(behavior.get("source_quote") or "").strip(),
    }
    return {
        **plan["source_work_receipt"]["last_result"],
        "source_symbol_refs": ["design-value:" + _sha(rebound)],
        "design_source_receipt": rebound,
    }


def verify_design_source_receipt(
    plan: Mapping[str, Any], *,
    behavior_id: str,
    source_name: str,
    source_requirement_id: str,
    original_source_quote: str,
    source_records: Sequence[Mapping[str, Any]] | None = None,
) -> None:
    """Recompile a source-bound plan and require unaltered input evidence."""
    fact = plan.get("design_source_receipt")
    if not isinstance(fact, Mapping) or fact.get("schema") != _DATA_SCHEMA:
        raise ValueError("DESIGN_DATA_SOURCE_RECEIPT_REQUIRED")
    if (fact.get("behavior_id") != behavior_id
            or fact.get("source_name") != source_name
            or fact.get("source_requirement_id") != source_requirement_id
            or fact.get("original_source_quote") != original_source_quote):
        raise ValueError("DESIGN_DATA_SOURCE_OWNER_DRIFT")
    if (fact.get("source_value_origin") != "new_unverified_game_design"
            or fact.get("source_value_sha256") != _sha(fact.get("source_value"))):
        raise ValueError("DESIGN_DATA_SOURCE_DIGEST_MISMATCH")
    if source_records is not None:
        direct_ref, owned = _exact_records(source_records, source_requirement_id, source_name)
        if (fact.get("source_records_sha256") != _sha(owned)
                or fact.get("owned_source_refs") != sorted(
                    str(row["record_ref"]) for row in owned)):
            raise ValueError("DESIGN_DATA_SOURCE_EVIDENCE_DRIFT")
        from .item_registration_data import check_catalog
        check_catalog(owned, fact.get("source_value"), direct_ref)
    root = fact.get("root_kind")
    value = fact["source_value"]
    if source_records is not None:
        from .runtime_data_record_views import (
            conversion_table_from_record, declared_literal_table, extend_conversion_table,
        )
        from .runtime_source_authority import _owned_resource_names_value
        matching = [row["record"] for row in owned
                    if _owned_resource_names_value(source_name, row["record"], row["record_ref"])]
        if len(matching) == 1:
            table = declared_literal_table(source_name, matching[0])
            if table is not None and value != table:
                raise ValueError("DESIGN_LITERAL_TABLE_VALUE_DRIFT")
            fixed = conversion_table_from_record(matching[0])
            if fixed is not None:
                if matching[0].get("runtime_conversion_table_complete", True):
                    if value != fixed and value != list(fixed.values()):
                        raise ValueError("DESIGN_CONVERSION_COMPLETE_TABLE_DRIFT")
                elif extend_conversion_table(fixed, value, record=matching[0]) != value:
                    raise ValueError("DESIGN_CONVERSION_FIXED_TABLE_DRIFT")
    actual_root = (
        "map" if isinstance(value, dict)
        else "list" if isinstance(value, list)
        else "string" if isinstance(value, str)
        else "boolean" if isinstance(value, bool)
        else "integer" if isinstance(value, int)
        else "number" if isinstance(value, float)
        else None
    )
    if actual_root != root:
        raise ValueError("DESIGN_DATA_SOURCE_ROOT_DRIFT")
    if fact.get("producer_format") == "cyclic_tick_schedule":
        from .host_clock_schedule import (
            CLOCK_SCHEDULE_CONTRACT, materialize_clock_schedule,
        )
        if (plan.get("source_contract") != CLOCK_SCHEDULE_CONTRACT
                or plan.get("clock_dependency") != "inspected_game_clock_required"):
            raise ValueError("DESIGN_DATA_CLOCK_CONTRACT_DRIFT")
        again = materialize_clock_schedule(
            value, plan.get("java_type"))
    else:
        if fact.get("producer_format") not in (None, "typed_readonly_data"):
            raise ValueError("DESIGN_DATA_PRODUCER_FORMAT_INVALID")
        again = _compile_typed_design_value(
            value, source_name, plan.get("java_type"))
    if (again["expression"] != plan.get("expression")
            or again["java_type"] != plan.get("java_type")
            or again["key_types"] != plan.get("key_types")
            or again["item_types"] != plan.get("item_types")
            or plan.get("source_symbol_refs") != ["design-value:" + _sha(fact)]
            or plan.get("provenance")
                != "host_authored_design_data_unverified"):
        raise ValueError("DESIGN_DATA_SOURCE_CODE_DRIFT")
