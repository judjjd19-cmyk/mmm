"""Fixed per-record source-platform support tasks for small Java models.

The content producer owns actual registered item/entity/data classes. A
source-platform worksheet record owns the separately implemented *connection*
to that content. Do not let a behavior registrar silently cover these records.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping


def source_platform_units(encoded, *, side):
    if not encoded:
        return []
    records = json.loads(encoded) if isinstance(encoded, str) else encoded
    if not isinstance(records, list):
        raise ValueError("SOURCE_PLATFORM_UNIT_LIST_INVALID")
    observed = set()
    units = []
    for row in records:
        if not isinstance(row, Mapping) or set(row) != {"record", "record_ref"}:
            raise ValueError("SOURCE_PLATFORM_UNIT_RECORD_INVALID")
        name = row["record_ref"]
        if not isinstance(name, str) or not name.strip() or name in observed:
            raise ValueError("SOURCE_PLATFORM_UNIT_ID_DUPLICATE_OR_MISSING")
        record = row["record"]
        if not isinstance(record, Mapping) or not record:
            raise ValueError("SOURCE_PLATFORM_UNIT_DATA_INVALID: " + name)
        observed.add(name)
        if name.startswith("resources_and_ui.displayed_state[") and str(side).upper() != "CLIENT":
            raise ValueError("SOURCE_PLATFORM_UNIT_SIDE_MISMATCH: " + name)
        # The original source record, not merely its row number, owns the
        # method identity. A changed requirement must invalidate stale Java
        # members even if the record index remains the same.
        canonical = json.dumps(
            {"record_ref": name, "record": dict(record)},
            ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            allow_nan=False,
        )
        method = "linkSourceRecord" + hashlib.sha256(
            canonical.encode("utf-8")).hexdigest()[:20]
        units.append({
            "kind": "method",
            "name": method,
            "source_platform_record_ref": name,
            "source_platform_record": dict(record),
            "purpose": (
                "Implement the exact live Java resource/registry/presentation "
                "connection described by this one source-owned worksheet record: "
                + name + ". Use materialized content owner classes, verified APIs "
                "and real identifiers. Never implement only a log, local object "
                "or placeholder; this method runs during the feature initializer."
            ),
        })
    return units


def required_source_platform_units(spec, *, host_mode):
    """Include every bound source job, independent of direct/repair engine."""
    if not host_mode:
        return []
    bindings = spec.get("bindings") or {}
    if not isinstance(bindings, Mapping):
        raise ValueError("SOURCE_PLATFORM_UNIT_BINDINGS_INVALID")
    if not (bindings.get("request_feature_entrypoint")
            and bindings.get("source_platform_records_json")):
        return []
    return source_platform_units(
        bindings["source_platform_records_json"], side=spec.get("side"),
    )


def verify_source_platform_source(source, spec):
    """Verify exact assigned source-unit ownership against generated Java AST.

    This is source-level structural proof, NOT evidence of Minecraft runtime
    behavior. Each bound source record must be a live helper that is invoked
    by the host lifecycle. A syntactically valid unconnected method, log, or
    empty helper cannot discharge a record. No free-text kind classification
    participates in this proof.
    """
    from collections import defaultdict

    from .java_region_parser import _name, _parse, _text
    from .host_java_statement_author import _executable_effect

    bindings = spec.get("bindings") or {}
    if (not isinstance(bindings, Mapping)
            or str(spec.get("side") or "").upper() != "COMMON"
            or not bindings.get("request_feature_entrypoint")
            or not bindings.get("source_platform_records_json")):
        return None
    required = source_platform_units(
        bindings["source_platform_records_json"], side=spec["side"])
    if not required:
        return None

    raw, root = _parse(source)
    expected_class = str(bindings.get("class_name") or "").strip()
    classes = [
        node for node in root.named_children
        if node.type == "class_declaration" and _name(node, raw) == expected_class
    ]
    if len(classes) != 1:
        raise ValueError("SOURCE_PLATFORM_CLASS_OWNER_MISSING")
    body = classes[0].child_by_field_name("body")
    declarations = defaultdict(list)
    for node in body.named_children:
        if node.type == "method_declaration":
            declarations[_name(node, raw)].append(node)
    init = declarations.get("onInitialize", ())
    if len(init) != 1:
        raise ValueError("SOURCE_PLATFORM_LIFECYCLE_REQUIRED")
    init_body = init[0].child_by_field_name("body")
    if init_body is None:
        raise ValueError("SOURCE_PLATFORM_LIFECYCLE_REQUIRED")
    invoked = defaultdict(int)
    lifecycle_calls = []
    for statement in init_body.named_children:
        # An unconditional exit makes every following statement unreachable,
        # even when it is a syntactically correct helper invocation.
        if statement.type in {"return_statement", "throw_statement"}:
            break
        # Only a top-level, unconditional host-owned lifecycle statement
        # proves registration. Calls under if(false), loops, lambdas or
        # unreachable helper methods must never count.
        if statement.type != "expression_statement":
            continue
        calls = [
            node for node in statement.named_children
            if node.type == "method_invocation"
        ]
        if len(calls) != 1:
            continue
        node = calls[0]
        owner = node.child_by_field_name("object")
        arguments = node.child_by_field_name("arguments")
        if ((owner is None or _text(raw, owner) == "this")
                and (arguments is None or not arguments.named_children)):
            invoked[_name(node, raw)] += 1
            lifecycle_calls.append(_name(node, raw))

    proof = []
    for unit in required:
        name = unit["name"]
        member = declarations.get(name, ())
        if len(member) != 1:
            raise ValueError("SOURCE_PLATFORM_REQUIRED_MEMBER_MISSING: " + name)
        if invoked[name] != 1:
            raise ValueError("SOURCE_PLATFORM_REQUIRED_MEMBER_NOT_CALLED: " + name)
        method_body = member[0].child_by_field_name("body")
        if method_body is None or not _executable_effect(
                _text(raw, method_body), source_connection=True):
            raise ValueError("SOURCE_PLATFORM_REQUIRED_MEMBER_NO_EFFECT: " + name)
        from .source_platform_data_compiler import (
            _SOURCE_TABLE, _SOURCE_GETTER, source_data_support_members,
        )
        if _SOURCE_TABLE in _text(raw, method_body):
            # A compiler repair must not silently swap the host-owned
            # ConcurrentMap, its visibility or the reader's missing-key
            # semantics. Check the exact published ABI, not only the
            # existence of a getter with a familiar name.
            storage, reader_source = source_data_support_members()
            fields = [
                item for item in body.named_children
                if item.type == "field_declaration"
                and _SOURCE_TABLE in _text(raw, item)
            ]
            if (len(fields) != 1
                    or _text(raw, fields[0]).strip() != storage.strip()):
                raise ValueError(
                    "SOURCE_PLATFORM_DATA_STORAGE_ABI_DRIFT: " + name)
            expected_reader = declarations.get(_SOURCE_GETTER, ())
            if (len(expected_reader) != 1
                    or _text(raw, expected_reader[0]).strip()
                       != reader_source.strip()):
                raise ValueError(
                    "SOURCE_PLATFORM_DATA_READER_ABI_DRIFT: " + name)
            # A "put" in a random map cannot prove this particular source
            # record has a producer. Verify the original immutable ref is the
            # first argument of a materialized host-owned data-table mutation.
            expected = json.dumps(unit["source_platform_record_ref"])
            writes = []
            for statement in method_body.named_children:
                if statement.type != "expression_statement":
                    continue
                for invocation in statement.named_children:
                    if invocation.type != "method_invocation":
                        continue
                    receiver = invocation.child_by_field_name("object")
                    arguments = invocation.child_by_field_name("arguments")
                    method_name = invocation.child_by_field_name("name")
                    params = arguments.named_children if arguments is not None else ()
                    if (receiver is not None
                            and _text(raw, receiver) == "this." + _SOURCE_TABLE
                            and method_name is not None
                            and _text(raw, method_name) == "put"
                            and len(params) == 2
                            and _text(raw, params[0]) == expected
                            and _text(raw, params[1]) not in {"null", "{}"}):
                        writes.append(invocation)
            reader = declarations.get(_SOURCE_GETTER, ())
            if len(reader) != 1 or len(writes) != 1:
                raise ValueError(
                    "SOURCE_PLATFORM_DATA_MATERIALIZATION_UNVERIFIED: " + name)
            # A mention of the table getter (for example in a dead branch)
            # is not a dataflow proof. The getter's actual return expression
            # must read the same host-owned field and requested key.
            reader_body = reader[0].child_by_field_name("body")
            reader_returns = (
                [child for child in reader_body.named_children
                 if child.type == "return_statement"]
                if reader_body is not None else []
            )
            if (len(reader_returns) != 1
                    or len(reader_returns[0].named_children) != 1
                    or _text(raw, reader_returns[0].named_children[0])
                       != _SOURCE_TABLE + ".get(recordRef)"):
                raise ValueError(
                    "SOURCE_PLATFORM_DATA_READER_NOT_RETURNING_DATA: " + name)
            from .source_platform_data_consumer import verify_source_data_consumed
            # The value must flow from this exact record's getter into an
            # executing, original-requirement behavior. A disconnected map
            # is not a completed source-platform integration.
            consumer_id = verify_source_data_consumed(
                source, spec, unit["source_platform_record_ref"])
            from .direct_feature_source import behavior_registrar_name
            registrar = behavior_registrar_name(consumer_id)
            if (invoked[registrar] != 1 or
                    lifecycle_calls.index(name) >= lifecycle_calls.index(registrar)):
                # The host initializes data before binding callbacks. A
                # repaired lifecycle that registers listeners first may expose
                # uninitialized configuration on the first live event.
                raise ValueError(
                    "SOURCE_PLATFORM_DATA_REGISTERED_BEFORE_INITIALIZATION: "
                    + name)
        else:
            consumer_id = None
        proof.append({
            "record_ref": unit["source_platform_record_ref"],
            "method": name,
            "source_present": True,
            "lifecycle_called": True,
            "effect_structurally_present": True,
            **({"consumer_id": consumer_id} if consumer_id else {}),
        })
    return {
        "schema_version": "mmm/source-platform-member-proof-v1",
        "source_sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
        "records": proof,
        "runtime_verified": False,
    }
