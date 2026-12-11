"""Fixed per-record source-platform support tasks for small Java models.

The content producer owns actual registered item/entity/data classes. A
source-platform worksheet record owns the separately implemented *connection*
to that content. Do not let a behavior registrar silently cover these records.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping


# A worksheet record's native operation must be grounded in its own
# *inspected* API category. Broad feature text ("show calendar") can retrieve
# java.awt.Component.isShowing, which cannot register Minecraft content.
# These are API owners, not implementations: Java compilation and source proof
# still decide whether the actual record was fulfilled.
_SOURCE_NATIVE_API_FAMILIES = {
    "registry": {
        "net.minecraft.core.Registry": {"register"},
        "net.minecraft.core.registries.BuiltInRegistries": {"register"},
    },
    "ui": {
        "net.minecraft.client.gui.screens.MenuScreens": {"register"},
    },
}


def structured_source_sync(record, record_ref):
    """Canonical synchronization work is an operation, not a static value.

    Keep the original trigger, values and recipients. State identity is
    resolved later against actual canonical bindings and live producers.
    Never infer a recipient permission or packet scope from prose.
    """
    import re

    if (not isinstance(record, Mapping) or not isinstance(record_ref, str)
            or not re.fullmatch(r"authority_and_network\.synchronization\[\d+\]", record_ref)):
        return None
    state, recipients, trigger = (record.get(key) for key in
                                  ("state", "recipients", "trigger"))
    if not isinstance(state, str) or not state.strip() or not isinstance(trigger, str) or not trigger.strip():
        raise ValueError("SOURCE_SYNC_RECORD_INVALID: " + record_ref)
    if isinstance(recipients, str):
        recipients = [recipients]
    if (not isinstance(recipients, (list, tuple)) or not recipients
            or any(not isinstance(row, str) or not row.strip() for row in recipients)):
        raise ValueError("SOURCE_SYNC_RECORD_INVALID: " + record_ref)
    names = [part.strip() for part in state.split(",") if part.strip()]
    # A descriptive source name is still a real producer obligation. Dropping
    # it here lets an empty payload pass downstream or loses a known alias.
    return {"record_ref": record_ref, "state": state, "state_names": list(dict.fromkeys(names)),
            "recipients": list(recipients), "trigger": trigger,
            "packet_authorized": False}


def source_sync_read_contracts(record, record_ref, contracts, *, state_names=None):
    """Return only actual typed reads; retain owners even when no read binds.

    Empty owner method lists deliberately reject writes/raw state access.
    This is not a new state declaration or an authorization to send packets.
    """
    sync = structured_source_sync(record, record_ref)
    if sync is None:
        return None
    allowed = {"readState_" + name for name in (
        sync["state_names"] if state_names is None else state_names)}
    return [{**row, "methods": [method for method in row.get("methods", ())
                                if isinstance(method, Mapping) and method.get("name") in allowed]}
            for row in contracts if isinstance(row, Mapping) and row.get("owner")]


def inspected_source_record_apis(record: Mapping, symbols: Mapping, *,
                                 record_ref: str | None = None) -> list[dict]:
    """Expose exact indexed methods for an owned source-record responsibility.

    Missing methods are not invented or replaced by random UI APIs. Other
    records retain their generic inspected context without fake specificity.
    """
    if not isinstance(record, Mapping) or not isinstance(symbols, Mapping):
        return []
    sync = structured_source_sync(record, record_ref)
    if sync is not None:
        # Exact installed callback ABI for a deferred semantic operation.
        # These are candidate registration/receiver contracts, never proof
        # that a particular clock or player event matches the original trigger.
        from .construction_file_api_evidence import prompt_symbol_record
        event_fields = {
            "net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents":
                {"START_SERVER_TICK", "END_SERVER_TICK", "START_WORLD_TICK", "END_WORLD_TICK"},
            "net.fabricmc.fabric.api.networking.v1.ServerPlayConnectionEvents":
                {"JOIN", "DISCONNECT"},
            "net.fabricmc.fabric.api.event.lifecycle.v1.ServerLifecycleEvents":
                {"SERVER_STARTED", "SERVER_STOPPING"},
        }
        receiver_methods = {
            "net.fabricmc.fabric.api.event.Event": {"register"},
            "net.minecraft.server.MinecraftServer": {"getPlayerList", "getAllLevels"},
            "net.minecraft.server.players.PlayerList": {"getPlayers"},
            "net.minecraft.server.level.ServerPlayer": {"getUUID"},
        }
        result = []
        for ref, row in symbols.items():
            if not isinstance(row, Mapping) or row.get("provenance") == "construction_plan":
                continue
            owner, kind, name = row.get("owner"), row.get("kind"), row.get("name")
            if not int(row.get("access", 0)) & 1 or row.get("side") == "CLIENT":
                continue
            if ((kind == "FIELD" and row.get("static") is True
                 and name in event_fields.get(owner, ()))
                    or (kind == "METHOD" and name in receiver_methods.get(owner, ()))):
                result.append({**prompt_symbol_record(row), "symbol_id": ref})
        return sorted(result, key=lambda row: row["symbol_id"])
    import re
    kind = re.sub(r"[^a-z0-9]+", "_", str(record.get("kind") or "").casefold()).strip("_")
    family = (
        "registry" if kind == "registry" or kind.endswith("_registry")
        else "ui" if kind in {"ui", "ui_contract", "screen_contract"}
        else None
    )
    if (isinstance(record_ref, str)
            and record_ref.startswith("resources_and_ui.assets[")
            and family == "registry"):
        # A worksheet *asset* named "registry" is not evidence of a native
        # Minecraft Registry<T> registration. It may denote a domain-owned
        # lookup/table coupled to other UI/data responsibilities. Only the
        # separate typed registries concern can supply that native ABI hint.
        # The asset obligation remains mandatory; missing materialization
        # must be produced upstream, never silently marked complete.
        return []
    checked = _SOURCE_NATIVE_API_FAMILIES.get(family, {})
    selected = []
    for ref, method in symbols.items():
        if (not isinstance(ref, str) or not isinstance(method, Mapping)
                or method.get("kind") != "METHOD"
                or method.get("name") not in checked.get(method.get("owner"), ())
                or not bool(method.get("static"))
                or not int(method.get("access", 0)) & 1
                or method.get("throws")):
            continue
        selected.append({
            "symbol_id": ref,
            "kind": "METHOD",
            "owner": method["owner"],
            "name": method["name"],
            "return_type": method.get("return_type"),
            "parameters": method.get("parameters", []),
            "static": True,
            "evidence": "inspected_target_symbol_index",
        })
    selected.sort(key=lambda row: row["symbol_id"])
    return selected[:12]


def _top_level_clause_boundaries(purpose: str) -> tuple[int, ...]:
    """Preserve complete lists and split only explicit top-level clauses.

    A comma-separated list is not a list of independent executable duties.
    Its nouns, types, keys, values and shared predicate may depend on each
    other. Do not fabricate a separate Java producer for each list element.
    Keep exact source offsets and split only explicit clause separators.
    """
    depth = 0
    quote = None
    escaped = False
    boundaries = []
    for pos, char in enumerate(purpose):
        if quote is not None:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
            continue
        # Apostrophes inside a word are not quotation delimiters.
        if char == "'" and pos > 0 and pos + 1 < len(purpose) and (
                purpose[pos - 1].isalnum() and purpose[pos + 1].isalnum()):
            continue
        if char in ('"', "'"):
            quote = char
        elif char in "([{":
            depth += 1
        elif char in ")]}":
            depth = max(0, depth - 1)
        elif depth == 0 and char in ";\n":
            if 0 < pos + 1 < len(purpose):
                boundaries.append(pos + 1)
    return tuple(boundaries)


def _atomic_source_spans(record: Mapping) -> tuple[tuple[int, int], ...]:
    """A lossless partition of one worksheet row into independent work slots."""
    purpose = str(record.get("purpose") or "")
    # Already materialized immutable values own one exact checksum-bound slot.
    if not purpose.strip() or "source_value" in record or "source_behavior" in record:
        return ((0, len(purpose)),)
    points = (0, *_top_level_clause_boundaries(purpose), len(purpose))
    spans = []
    for left, right in zip(points, points[1:]):
        if purpose[left:right].strip().strip(";,."):
            spans.append((left, right))
        elif spans:
            first, _ = spans[-1]
            spans[-1] = (first, right)
    if not spans:
        return ((0, len(purpose)),)
    if spans[0][0] != 0:
        spans[0] = (0, spans[0][1])
    if spans[-1][1] != len(purpose):
        spans[-1] = (spans[-1][0], len(purpose))
    if len(spans) > 32:
        raise ValueError("SOURCE_PLATFORM_ATOMIC_WORK_BUDGET_EXCEEDED")
    if "".join(purpose[a:b] for a, b in spans) != purpose:
        raise ValueError("SOURCE_PLATFORM_ATOMIC_SOURCE_COVERAGE_DRIFT")
    return tuple(spans)


def source_platform_units(encoded, *, side):
    if not encoded:
        return []
    records = json.loads(encoded) if isinstance(encoded, str) else encoded
    if not isinstance(records, list):
        raise ValueError("SOURCE_PLATFORM_UNIT_LIST_INVALID")
    observed = set()
    units = []
    for row in records:
        if (not isinstance(row, Mapping)
                or set(row) not in ({"record", "record_ref"},
                                    {"record", "record_ref", "source_partition"})):
            raise ValueError("SOURCE_PLATFORM_UNIT_RECORD_INVALID")
        name = row["record_ref"]
        if not isinstance(name, str) or not name.strip() or name in observed:
            raise ValueError("SOURCE_PLATFORM_UNIT_ID_DUPLICATE_OR_MISSING")
        record = row["record"]
        if not isinstance(record, Mapping) or not record:
            raise ValueError("SOURCE_PLATFORM_UNIT_DATA_INVALID: " + name)
        observed.add(name)
        execution_side = str(side).upper()
        if execution_side not in {"COMMON", "CLIENT"}:
            raise ValueError("SOURCE_PLATFORM_UNIT_SIDE_MISMATCH: " + name)
        # Apply the same side contract as the work planner. Only a checked
        # asset partition can override the default execution side.
        if name.startswith("resources_and_ui."):
            concern = name.split(".", 1)[1].partition("[")[0]
            if concern in {"data_resources", "registries", "displayed_state", "assets"}:
                from .source_platform_work import _source_side
                expected_side = _source_side(concern, record)
                if (row.get("source_partition") is not None and concern != "assets"
                        or concern == "assets" and row.get("source_partition") is not None
                        and expected_side is None
                        or row.get("source_partition") is None and expected_side is not None
                        and expected_side != execution_side
                        or expected_side is None and concern == "assets" and execution_side == "CLIENT"):
                    raise ValueError("SOURCE_PLATFORM_UNIT_SIDE_MISMATCH: " + name)
        elif name.startswith("authority_and_network.synchronization[") and execution_side != "COMMON":
            raise ValueError("SOURCE_PLATFORM_UNIT_SIDE_MISMATCH: " + name)
        # The original source record, not merely its row number, owns the
        # method identity. A changed requirement must invalidate stale Java
        # members even if the record index remains the same.
        canonical = json.dumps(
            {"record_ref": name, "record": dict(record)},
            ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            allow_nan=False,
        )
        spans = _atomic_source_spans(record)
        partition = row.get("source_partition")
        if partition is not None:
            from .source_platform_partitions import assigned_part_indices
            indices = assigned_part_indices(record, partition, side=side)
        else:
            indices = tuple(range(len(spans)))
        original_purpose = str(record.get("purpose") or "")
        parent_id = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:20]
        for ordinal in indices:
            start, end = spans[ordinal]
            fragment = original_purpose[start:end]
            responsibility = fragment.strip(" ,;\n")
            if not responsibility:
                # Some canonical records are structured contracts (e.g. a
                # state/recipient/trigger tuple), not prose purpose fields.
                # Keep their exact original record and zero-length prose span;
                # the implementation task must still receive the actual duty.
                responsibility = json.dumps(
                    {key: value for key, value in record.items()
                     if key != "source_requirement_id"},
                    ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            identity = canonical + ":" + str(start) + ":" + str(end)
            if partition is not None:
                identity += ":" + str(side).upper()
                from .source_platform_partitions import scoped_responsibility
                responsibility = scoped_responsibility(
                    responsibility, partition["routes"][ordinal], str(side).upper())
            unit_id = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:20]
            method = "linkSourceRecord" + (
                parent_id if len(spans) == 1 and partition is None else unit_id
            )
            atomic_ref = (
                name if len(spans) == 1 else name + "#part" + str(ordinal)
            )
            if partition is not None and str(side).upper() == "CLIENT":
                atomic_ref += "#client"
            units.append({
                "kind": "method",
                "name": method,
                "source_platform_record_ref": name,
                "source_platform_record": dict(record),
                **({"source_platform_partition": dict(partition)} if partition is not None else {}),
                "source_platform_atomic": {
                    "record_ref": name,
                    "atomic_ref": atomic_ref,
                    "index": ordinal,
                    "count": len(spans),
                    "start": start,
                    "end": end,
                    "source_text": fragment,
                    "responsibility": responsibility,
                    **({"execution_side": str(side).upper(), "route": partition["routes"][ordinal]}
                       if partition is not None else {}),
                },
                "purpose": (
                    "Implement the independent source/runtime obligation "
                    + atomic_ref + ". Record kind: "
                    + str(record.get("kind") or "unspecified")
                    + ". EXACT ORIGINAL UNIT: " + responsibility
                    + ". Use actual source-owned producers and inspected APIs; "
                    "a log, detached temporary object or unrelated dispatcher "
                    "does not fulfill this work. Preserve the original activation "
                    "and each real output."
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
    if not ((bindings.get("request_feature_entrypoint")
             or (str(spec.get("side") or "").upper() == "CLIENT"
                 and bindings.get("source_presentation_entrypoint")))
            and bindings.get("source_platform_records_json")):
        return []
    return source_platform_units(
        bindings["source_platform_records_json"], side=spec.get("side"),
    )


def verify_source_platform_source(source, spec, *, runtime_bindings=None, runtime_plans=None,
                                  storage_plans=None, state_contracts=(), sync_plans=None):
    """Verify exact assigned source-unit ownership against generated Java AST.

    This is source-level structural proof, NOT evidence of Minecraft runtime
    behavior. A record must reach its lifecycle helper, a checked runtime
    value, or the typed host's bound snapshot transport. An unconnected
    method, log, or empty helper cannot discharge a record.
    """
    from collections import defaultdict

    from .java_region_parser import _name, _parse, _text
    from .host_java_statement_author import _executable_effect

    bindings = spec.get("bindings") or {}
    side = str(spec.get("side") or "").upper()
    if (not isinstance(bindings, Mapping)
            or side not in {"COMMON", "CLIENT"}
            or not (bindings.get("request_feature_entrypoint")
                    or (side == "CLIENT" and bindings.get("source_presentation_entrypoint")))
            or not bindings.get("source_platform_records_json")):
        return None
    required = source_platform_units(
        bindings["source_platform_records_json"], side=side)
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
    init_name = "onInitializeClient" if side == "CLIENT" else "onInitialize"
    init = declarations.get(init_name, ())
    if len(init) != 1:
        raise ValueError("SOURCE_PLATFORM_LIFECYCLE_REQUIRED")
    init_body = init[0].child_by_field_name("body")
    if init_body is None:
        raise ValueError("SOURCE_PLATFORM_LIFECYCLE_REQUIRED")
    invoked = defaultdict(int)
    invocation_order = {}
    for position, statement in enumerate(init_body.named_children):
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
            called = _name(node, raw)
            invoked[called] += 1
            invocation_order.setdefault(called, position)

    from .source_runtime_reuse import connected_runtime_source_aliases
    reused = connected_runtime_source_aliases(raw, body, invoked)
    required_names = {unit["name"] for unit in required}
    if set(reused) - required_names:
        raise ValueError("SOURCE_RUNTIME_REUSE_UNKNOWN_SOURCE_ATOM")
    if runtime_bindings is not None:
        from .source_runtime_reuse import verify_runtime_binding_manifest
        verify_runtime_binding_manifest(required, reused, runtime_bindings, runtime_plans)
    from .source_platform_data_compiler import verify_materialized_source_data
    verified_data_members = verify_materialized_source_data(raw, body, required)
    proof = []
    admitted_bodies = set()
    storage_outputs = []
    source_consumers = []
    if storage_plans is not None and not isinstance(storage_plans, Mapping):
        raise ValueError("SOURCE_STORAGE_MANIFEST_INVALID")
    observed_storage = set()
    observed_sync = set()
    from .source_cross_side_reads import bound_snapshot_delivery
    deliveries = json.loads(bindings.get("source_cross_side_delivery_json") or "{}")
    for unit in required:
        name = unit["name"]
        member = declarations.get(name, ())
        snapshot = bound_snapshot_delivery(unit, deliveries)
        if snapshot and not member and not invoked[name]:
            atom = unit["source_platform_atomic"]
            proof.append({
                "record_ref": atom["record_ref"],
                "atomic_ref": atom["atomic_ref"],
                "source_start": atom["start"],
                "source_end": atom["end"],
                "source_sha256": hashlib.sha256(atom["source_text"].encode("utf-8")).hexdigest(),
                "source_present": True,
                "lifecycle_called": False,
                "effect_structurally_present": False,
                "typed_snapshot_fields": snapshot,
            })
            continue
        if len(member) != 1:
            raise ValueError("SOURCE_PLATFORM_REQUIRED_MEMBER_MISSING: " + name)
        if name in reused:
            if invoked[name] != 0:
                raise ValueError("SOURCE_RUNTIME_REUSE_VALUE_CALLED_AS_LIFECYCLE")
            from .source_platform_data_compiler import source_data_candidate
            if source_data_candidate(unit):
                raise ValueError("SOURCE_RUNTIME_REUSE_IMMUTABLE_SOURCE_REPLACED")
            atom = unit["source_platform_atomic"]
            proof.append({
                "record_ref": unit["source_platform_record_ref"],
                "atomic_ref": atom["atomic_ref"],
                "source_start": atom["start"], "source_end": atom["end"],
                "source_sha256": hashlib.sha256(
                    atom["source_text"].encode("utf-8")).hexdigest(),
                "method": name,
                "source_present": True,
                "lifecycle_called": False,
                "effect_structurally_present": False,
                "typed_runtime_output_connected": True,
                **reused[name],
            })
            continue
        if invoked[name] != 1:
            raise ValueError("SOURCE_PLATFORM_REQUIRED_MEMBER_NOT_CALLED: " + name)
        method_body = member[0].child_by_field_name("body")
        effect_body = method_body
        producer_owner = producer_method = None
        storage_digest = None
        storage = None
        # The new source-graph compiler builds a real typed producer before
        # linking it from the host lifecycle. The link alone is NOT an effect:
        # traverse its exact target, require the only unconditional statement
        # to call the bound producer, and inspect that producer's body.
        from .source_owned_producers import (
            source_producer_owner, source_producer_method,
        )
        expected_owner = source_producer_owner(
            unit["source_platform_record_ref"], unit["source_platform_record"])
        expected_method = source_producer_method(unit["source_platform_atomic"])
        nested = [
            node for node in body.named_children
            if node.type == "class_declaration"
            and _name(node, raw) == expected_owner
        ]
        if nested:
            if len(nested) != 1:
                raise ValueError("SOURCE_PLATFORM_PRODUCER_OWNER_DUPLICATED: " + name)
            link_statements = (method_body.named_children
                               if method_body is not None else ())
            if (len(link_statements) != 1
                    or link_statements[0].type != "expression_statement"):
                raise ValueError("SOURCE_PLATFORM_PRODUCER_LINK_INVALID: " + name)
            invocations = [
                child for child in link_statements[0].named_children
                if child.type == "method_invocation"
            ]
            if len(invocations) != 1 or _text(raw, invocations[0]).replace(
                    " ", "") != expected_owner + "." + expected_method + "()":
                raise ValueError("SOURCE_PLATFORM_PRODUCER_LINK_INVALID: " + name)
            nested_body = nested[0].child_by_field_name("body")
            producers = [
                node for node in nested_body.named_children
                if node.type == "method_declaration"
                and _name(node, raw) == expected_method
            ] if nested_body is not None else []
            if len(producers) != 1 or "static" not in _text(
                    raw, producers[0]).split("void", 1)[0].split():
                raise ValueError("SOURCE_PLATFORM_PRODUCER_METHOD_MISSING: " + name)
            effect_body = producers[0].child_by_field_name("body")
            producer_owner, producer_method = expected_owner, expected_method
            from .source_producer_abi import verify_materialized_storage
            storage = verify_materialized_storage(
                raw, nested[0],
                {**unit["source_platform_atomic"], "method": expected_method},
                producers[0],
            )
            source_consumers.append({
                "owner": expected_owner, "method": producers[0],
                "index": invocation_order[name],
                "atomic_ref": unit["source_platform_atomic"]["atomic_ref"],
                "requirement_id": unit["source_platform_record"].get("source_requirement_id"),
                "source_record": unit["source_platform_record"],
            })
            if storage is not None:
                source_consumers[-1]["storage_plan"] = storage
                storage_ref = storage["atomic_ref"]
                observed_storage.add(storage_ref)
                if storage_plans is not None:
                    from .source_storage_evidence import verify_storage_plan
                    storage_digest = verify_storage_plan(
                        raw, producers[0], storage, storage_plans.get(storage_ref), owner=expected_owner)
                    if not storage_plans[storage_ref]["plan"].get("consumer_atomic_ref"):
                        raise ValueError("SOURCE_STORAGE_CONSUMER_ROUTE_REQUIRED: " + storage_ref)
                storage_outputs.append({
                    "owner": expected_owner, "plan": storage,
                    "index": invocation_order[name],
                    "consumer_atomic_ref": (storage_plans.get(storage_ref, {}).get("plan", {})
                                            .get("consumer_atomic_ref")
                                            if storage_plans is not None else None),
                    "requirement_id": unit["source_platform_record"].get("source_requirement_id"),
                    "source_record": unit["source_platform_record"],
                })
        sync_proof = None
        if structured_source_sync(unit["source_platform_record"], unit["source_platform_record_ref"]) is not None:
            if producer_owner is None:
                raise ValueError("SOURCE_SYNC_CALLBACK_OWNER_REQUIRED: " + name)
            from .source_sync_callback import verify_sync_binding
            sync_atom = {**unit["source_platform_atomic"], "record": unit["source_platform_record"]}
            reference = sync_atom["atomic_ref"]
            if sync_plans is not None and reference not in sync_plans:
                raise ValueError("SOURCE_SYNC_CALLBACK_PLAN_MISSING: " + reference)
            from .source_consumer_inputs import required_storage_readers
            sync_proof = verify_sync_binding(
                raw, nested[0], producers[0], sync_atom, state_contracts=state_contracts,
                expected_plan=sync_plans.get(reference) if sync_plans is not None else None,
                required_readers=required_storage_readers(required, storage_plans, reference),
                source_atoms=[{**item["source_platform_atomic"], "record": item["source_platform_record"]}
                              for item in required],
                state_section=json.loads(spec.get("bindings", {}).get("shared_state_contract_json") or "{}"),
                ui_delivery=json.loads(bindings.get("source_ui_delivery_routes_json") or "{}").get(unit["source_platform_record_ref"]))
            # Storage verification must inspect the actual callback, not the
            # registration expression. The callback's execution starts only
            # after this host-owned lifecycle registration is installed.
            callback_method = next(node for node in nested_body.named_children
                                   if node.type == "method_declaration"
                                   and _name(node, raw) == sync_proof["callback"])
            source_consumers[-1]["method"] = callback_method
            source_consumers[-1]["deferred_transfer"] = True
            observed_sync.add(reference)
        if storage is not None:
            # Exact storage writes were independently checked above.
            # Their effect is proven only by the connected downstream DAG
            # below, including a scalar assignment to a private owned slot.
            has_effect = True
        elif producer_owner is not None:
            from .source_owned_producers import verify_source_owner_effect
            has_effect = verify_source_owner_effect(raw, nested[0], producers[0])
        else:
            has_effect = effect_body is not None and _executable_effect(
                _text(raw, effect_body), source_connection=True)
        if not has_effect:
            raise ValueError("SOURCE_PLATFORM_REQUIRED_MEMBER_NO_EFFECT: " + name)
        # Different source obligations cannot be proved by identical cloned
        # effects. Compare syntax-tree leaf tokens (excluding formatting).
        pending = [effect_body]
        tokens = []
        while pending:
            current = pending.pop()
            if current.children:
                pending.extend(reversed(current.children))
            elif current.type not in {"line_comment", "block_comment"}:
                tokens.append((current.type, _text(raw, current)))
        body_identity = (unit["source_platform_record_ref"], tuple(tokens))
        if body_identity in admitted_bodies:
            raise ValueError(
                "SOURCE_PLATFORM_ATOMIC_EFFECT_DUPLICATED: "
                + unit["source_platform_atomic"]["atomic_ref"])
        admitted_bodies.add(body_identity)
        atom = unit["source_platform_atomic"]
        proof.append({
            "record_ref": unit["source_platform_record_ref"],
            "atomic_ref": atom["atomic_ref"],
            "source_start": atom["start"],
            "source_end": atom["end"],
            "source_sha256": hashlib.sha256(
                atom["source_text"].encode("utf-8")).hexdigest(),
            "method": name,
            "source_present": True,
            "lifecycle_called": True,
            "effect_structurally_present": True,
            **({"sync_callback": sync_proof} if sync_proof is not None else {}),
            **({"storage_output": True} if storage is not None else {}),
            **({"storage_plan_sha256": storage_digest} if storage_digest else {}),
            **({"materialized_data_verified": True,
                "data_source_sha256": unit["source_platform_record"]["source_value_sha256"]}
               if name in verified_data_members else {}),
            **({"producer_owner": producer_owner,
                "producer_method": producer_method,
                "producer_body_checked": True}
               if producer_owner is not None else {}),
        })
    if storage_plans is not None and set(storage_plans) != observed_storage:
        raise ValueError("SOURCE_STORAGE_MANIFEST_COVERAGE_DRIFT")
    if sync_plans is not None and set(sync_plans) != observed_sync:
        raise ValueError("SOURCE_SYNC_CALLBACK_MANIFEST_COVERAGE_DRIFT")
    from .source_producer_abi import verify_connected_storage_consumers
    verify_connected_storage_consumers(raw, root, storage_outputs, source_consumers)
    return {
        "schema_version": "mmm/source-platform-member-proof-v1",
        "source_sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
        "records": proof,
        "runtime_verified": False,
    }
