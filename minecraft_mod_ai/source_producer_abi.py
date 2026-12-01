"""Typed, source-owned storage declarations; no model-authored Java type strings.

Only concrete Java types, actual materialized registered values, and explicit
storage requirements are admitted. Allocation is not a source effect or proof
of a connected consumer. Native operations retain the independent API gate.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping

_VALUE_TYPES = (
    "java.lang.String", "java.lang.Boolean", "java.lang.Integer",
    "java.lang.Long", "java.lang.Double", "java.lang.Float",
    "java.lang.Byte", "java.lang.Short", "java.lang.Character",
    "java.util.UUID",
)
_STORAGE = {
    "list": ("java.util.List", "java.util.ArrayList", 1),
    "set": ("java.util.Set", "java.util.LinkedHashSet", 1),
    "map": ("java.util.Map", "java.util.LinkedHashMap", 2),
}
_NESTED = {"map_list": "list", "map_set": "set"}
_EFFECT_MODES = frozenset({"native_operation", "authored_operation"})
_MODES = ("native_operation", "authored_operation", *_STORAGE, *_NESTED, "scalar", "source_required")
_IDENTIFIER = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_FQCN = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*(?:\.[A-Za-z_$][A-Za-z0-9_$]*)+")
_FIELD_PREFIX = "__mmmSourceSlot"
_READER_PREFIX = "readSourcePart"


def storage_types(registered_fields):
    """Use only actual materialized element types plus concrete JDK values."""
    return tuple(dict.fromkeys((*_VALUE_TYPES, *sorted({
        row["type"] for row in registered_fields
        if isinstance(row, Mapping) and isinstance(row.get("type"), str)
        and _FQCN.fullmatch(row["type"])
        and row["type"] != "java.lang.Object"
    }))))


def storage_identity(atom):
    method = atom.get("method")
    if not isinstance(method, str) or not re.fullmatch(
            r"produceSourcePart[a-f0-9]{20}", method):
        raise ValueError("SOURCE_STORAGE_ATOMIC_ID_INVALID")
    suffix = method.removeprefix("produceSourcePart")
    return _FIELD_PREFIX + suffix, _READER_PREFIX + suffix


def compile_storage(atom, mode, types, type_indices):
    """Compile a semantic slot selection into immutable field/getter ABI."""
    if mode == "scalar":
        interface, implementation, arity = None, None, 1
    elif mode in _STORAGE or mode in _NESTED:
        interface, implementation, arity = _STORAGE["map" if mode in _NESTED else mode]
    else:
        raise ValueError("SOURCE_STORAGE_KIND_INVALID")
    if (not isinstance(type_indices, (list, tuple)) or len(type_indices) != arity
            or any(type(i) is not int or not 0 <= i < len(types)
                   for i in type_indices)):
        raise ValueError("SOURCE_STORAGE_TYPE_SELECTION_INVALID")
    selected = [types[i] for i in type_indices]
    if any(not isinstance(t, str) or not _FQCN.fullmatch(t)
           or t == "java.lang.Object" for t in selected):
        raise ValueError("SOURCE_STORAGE_UNBOUND_TYPE")
    field, reader = storage_identity(atom)
    if mode == "scalar":
        # No fabricated default or mutable custom object. The exact boxed
        # immutable scalar has to be written by its producer before reading.
        if selected[0] not in _VALUE_TYPES:
            raise ValueError("SOURCE_STORAGE_SCALAR_TYPE_UNSUPPORTED")
        return {"atomic_ref": atom["atomic_ref"], "method": atom["method"],
                "field": field, "reader": reader, "kind": mode, "types": selected,
                "java_type": selected[0], "initializer": "null"}
    rendered = list(selected)
    if mode in _NESTED:
        rendered[1] = _STORAGE[_NESTED[mode]][0] + "<" + rendered[1] + ">"
    java_type = interface + "<" + ", ".join(rendered) + ">"
    return {
        "atomic_ref": atom["atomic_ref"], "method": atom["method"],
        "field": field, "reader": reader, "kind": mode,
        "types": selected, "java_type": java_type,
        "initializer": "new " + implementation + "<>()",
    }


def storage_field(plan):
    return {"name": plan["field"], "type": plan["java_type"],
            "visibility": "private", "static": True, "final": plan["kind"] != "scalar",
            "host_storage_plan": plan}


def storage_reader(plan):
    return {"name": plan["reader"], "return_type": plan["java_type"],
            "visibility": "public", "static": True, "type_parameters": "",
            "parameters": [], "throws": [], "annotations": [],
            "host_storage_reader": plan}


def reader_expression(plan):
    # Copy the container so the consumer cannot silently mutate the producer.
    # The source type remains exactly the type chosen from the real catalogue.
    if plan["kind"] == "scalar":
        return "java.util.Objects.requireNonNull(" + plan["field"] + ")"
    if plan["kind"] in _NESTED:
        inner = _NESTED[plan["kind"]]
        implementation = _STORAGE[inner][1]
        wrapper = "unmodifiableList" if inner == "list" else "unmodifiableSet"
        return ("java.util.Collections.unmodifiableMap(" + plan["field"]
                + ".entrySet().stream().collect(java.util.stream.Collectors.toMap("
                + "entry -> entry.getKey(), entry -> java.util.Collections."
                + wrapper + "(new " + implementation + "<>(entry.getValue())), "
                + "(left, right) -> left, java.util.LinkedHashMap::new)))")
    interface, implementation, _arity = _STORAGE[plan["kind"]]
    wrapper = {"list": "unmodifiableList", "set": "unmodifiableSet",
               "map": "unmodifiableMap"}[plan["kind"]]
    return ("java.util.Collections." + wrapper + "(new " + implementation
            + "<>(" + plan["field"] + "))")


def registered_population_candidates(plan, fields):
    """Concrete checked source operands grouped by the actual Java slot type."""
    result = []
    for kind in plan["types"]:
        candidates = sorted((dict(row) for row in fields
                             if row.get("type") == kind),
                            key=lambda row: str(row.get("ref", "")))
        if any(not isinstance(row.get("ref"), str)
               or not isinstance(row.get("owner"), str) or not _FQCN.fullmatch(row["owner"])
               or not isinstance(row.get("name"), str) or not _IDENTIFIER.fullmatch(row["name"])
               or not isinstance(row.get("source_hash"), str)
               or not re.fullmatch(r"[a-f0-9]{64}", row["source_hash"])
               for row in candidates):
            raise ValueError("SOURCE_STORAGE_REGISTERED_OPERAND_INVALID")
        if len({row["ref"] for row in candidates}) != len(candidates):
            raise ValueError("SOURCE_STORAGE_REGISTERED_OPERAND_DUPLICATE")
        result.append(candidates)
    return result


def compile_registered_population(plan, candidates, selections):
    """Lower exact materialized Java field references; never invent values."""
    if len(candidates) != len(plan["types"]) or not selections:
        raise ValueError("SOURCE_STORAGE_REGISTERED_POPULATION_EMPTY")
    seen = set()
    statements = []
    for selection in selections:
        if (len(selection) != len(candidates)
                or any(type(index) is not int or not 0 <= index < len(candidates[pos])
                       for pos, index in enumerate(selection))):
            raise ValueError("SOURCE_STORAGE_REGISTERED_OPERAND_SELECTION_INVALID")
        rows = [candidates[pos][index] for pos, index in enumerate(selection)]
        if any(row["type"] != kind for row, kind in zip(rows, plan["types"], strict=True)):
            raise ValueError("SOURCE_STORAGE_REGISTERED_OPERAND_TYPE_MISMATCH")
        identity = tuple(row["ref"] for row in rows) if plan["kind"] in _NESTED else rows[0]["ref"]
        if identity in seen:
            raise ValueError("SOURCE_STORAGE_REGISTERED_KEY_DUPLICATE")
        seen.add(identity)
        values = [row["owner"] + "." + row["name"] for row in rows]
        if plan["kind"] in _NESTED:
            implementation = _STORAGE[_NESTED[plan["kind"]]][1]
            statements.append(plan["field"] + ".computeIfAbsent(" + values[0]
                              + ", key -> new " + implementation + "<>()).add("
                              + values[1] + ");")
        else:
            operation = "put" if plan["kind"] == "map" else "add"
            statements.append(plan["field"] + "." + operation + "(" + ", ".join(values) + ");")
    return statements


def producer_operation_catalog(atom, fields, symbols, *, atom_api_catalogue=None):
    """Carry actual registered values and inspected native signatures to ABI selection.

    The registered catalogue is derived from materialized source, not from
    the model's proposed Java names. Native signatures use the same
    record-specific inspection as the subsequent body author.
    """
    from .source_platform_member_units import inspected_source_record_apis

    registered = []
    seen = set()
    for row in fields:
        if (not isinstance(row, Mapping)
                or not isinstance(row.get("ref"), str)
                or not isinstance(row.get("owner"), str)
                or not _FQCN.fullmatch(row["owner"])
                or not isinstance(row.get("name"), str)
                or not _IDENTIFIER.fullmatch(row["name"])
                or not isinstance(row.get("type"), str)
                or not _FQCN.fullmatch(row["type"])
                or not isinstance(row.get("source_hash"), str)
                or not re.fullmatch(r"[a-f0-9]{64}", row["source_hash"])
                or row["ref"] in seen):
            raise ValueError("SOURCE_PRODUCER_OPERAND_CATALOGUE_INVALID")
        seen.add(row["ref"])
        registered.append({k: row[k] for k in
                           ("ref", "owner", "name", "type", "source_hash")})
    evidence = (atom_api_catalogue or {}).get(atom.get("atomic_ref"))
    native = (evidence.get("target_api", ()) if evidence is not None else
              inspected_source_record_apis(atom["record"], symbols or {},
                                           record_ref=atom["record_ref"]))
    return {
        "registered_operands": sorted(registered, key=lambda row: row["ref"]),
        "inspected_native_operations": native,
    }


def _output_abi_summary(plan):
    """Retain the reader ABI, not the entire previous generation transaction.

    Full operand identities, selected entries and compiled Java remain in
    the host plan and its journal. The next atom needs the callable output
    contract; re-serializing those private internals grows context needlessly.
    """
    keys = ("atomic_ref", "kind", "types", "java_type", "method", "field", "reader")
    summary = {key: plan[key] for key in keys}
    summary["entry_count"] = len(plan.get("registered_population",
                                         plan.get("mixed_entries", ())))
    summary["plan_sha256"] = hashlib.sha256(json.dumps(
        plan, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()).hexdigest()
    return summary


def _registered_entry_capacity(plan, candidates):
    if not candidates or not all(candidates):
        return 0
    capacity = len(candidates[0])
    if plan["kind"] in _NESTED:
        capacity *= len(candidates[1])
    # This is the existing host collection-work bound, not an instruction
    # to populate that many entries. The model must declare its intended size.
    return min(256, capacity)


def _selection_catalogue(candidates):
    """Group exact indices by owner/type. Source hashes stay on the host."""
    result = []
    for page in candidates:
        groups = {}
        for index, row in enumerate(page):
            groups.setdefault((row["owner"], row["type"]), []).append(
                {"index": index, "name": row["name"]})
        result.append([{"owner": owner, "type": kind, "members": members}
                       for (owner, kind), members in groups.items()])
    return result


def _select_registered_entries(atom, plan, candidates, choose, count, *, initial=(),
                               recovery=None):
    """Commit bounded pages of typed operand indices, not a Cartesian sweep.

    Keep exact selected indices on the host, validate each page as a
    transaction, and never advance a page after an invalid model response.
    """
    maximum = _registered_entry_capacity(plan, candidates)
    if type(count) is not int or not len(initial) <= count <= maximum or count < 1:
        raise ValueError("SOURCE_STORAGE_POPULATION_COUNT_INVALID")
    nested = plan["kind"] in _NESTED
    entries = [list(row) for row in initial]
    used = {tuple(row) if nested else row[0] for row in entries}
    if len(used) != len(entries):
        raise ValueError("SOURCE_STORAGE_REGISTERED_KEY_DUPLICATE")

    def single_entry(*, recovery=None):
        selected = []
        for pos, page in enumerate(candidates):
            if nested:
                allowed = ([i for i in range(len(page))
                            if any((i, j) not in used for j in range(len(candidates[1])))]
                           if pos == 0 else
                           [i for i in range(len(page)) if (selected[0], i) not in used])
            else:
                allowed = [i for i in range(len(page)) if pos != 0 or i not in used]
            # A closed enum removes duplicate choices from the decoder itself.
            # Unresolved remains a legitimate result, never force a different
            # but semantically unrelated registered value to fill the quota.
            if not allowed:
                raise ValueError("SOURCE_STORAGE_REGISTERED_DOMAIN_EXHAUSTED")
            index = choose(atom, "entry_" + str(len(entries)) + "_operand_" + str(pos),
                {"index": {"type": "integer", "enum": [*allowed, -1]}},
                {"storage": plan, "entry_index": len(entries), "operand_index": pos,
                 "intended_entry_count": count,
                 "registered_operands": [dict(index=i, **page[i]) for i in allowed],
                 "accepted_entries": entries, "selected_operands": selected,
                 "selection_contract": "Choose an admissible operand required by the original source. Use -1 if none is semantically justified.",
                 "page_recovery": recovery})["index"]
            if index == -1:
                from .generation_source_recovery import SourceDependencyFailure
                raise SourceDependencyFailure("SOURCE_STORAGE_POPULATION_UNRESOLVED",
                                              atomic_ref=atom["atomic_ref"])
            if type(index) is not int or index not in allowed:
                raise ValueError("SOURCE_STORAGE_REGISTERED_OPERAND_SELECTION_INVALID")
            selected.append(index)
        return selected

    # Small scalar work retains the original exact-selection contract.
    # Larger work gets at most four rows per atomic response, with a bounded
    # repair frontier. No single-call response needs to contain a whole table.
    # A durable owner-bound recovery intent must actually change the
    # inference frontier, not just the journal identity.
    scalar_recovery = recovery
    while len(entries) < count:
        remaining = count - len(entries)
        if remaining == 1 or scalar_recovery is not None:
            row = single_entry(recovery=scalar_recovery)
            used.add(tuple(row) if nested else row[0])
            entries.append(row)
            continue
        size = min(4, remaining)
        props = {"key": {"type": "integer", "minimum": 0,
                         "maximum": len(candidates[0]) - 1}}
        if len(candidates) == 2:
            props["value"] = {"type": "integer", "minimum": 0,
                              "maximum": len(candidates[1]) - 1}
        schema = {"rows": {"type": "array", "minItems": size, "maxItems": size,
                           "items": {"type": "object", "properties": props,
                                     "required": list(props), "additionalProperties": False}}}
        # Only exact indices and compact owner/member declarations are needed.
        # The decoder cannot create an unregistered field or change its type.
        context = {"storage": plan, "intended_entry_count": count,
                   "page_start": len(entries), "page_size": size,
                   "operand_catalogues": _selection_catalogue(candidates),
                   "accepted_entries": entries,
                   "row_contract": "Each row contains a key/element index and, when required, a value index. Select only source-required entries. Do not repeat keys (or identical pairs in nested maps)."}
        rejected = None
        for attempt in range(2):
            answer = choose(atom, f"entry_page_{len(entries)}_{attempt}", schema,
                            {**context, "rejected_page": rejected})["rows"]
            if not isinstance(answer, list) or len(answer) != size:
                rejected = {"reason": "wrong_page_size"}
                continue
            staged = []
            staged_keys = set()
            for row in answer:
                if not isinstance(row, Mapping) or set(row) != set(props):
                    break
                indices = [row[key] for key in props]
                if any(type(i) is not int or not 0 <= i < len(candidates[pos])
                       for pos, i in enumerate(indices)):
                    break
                identity = tuple(indices) if nested else indices[0]
                if identity in used or identity in staged_keys:
                    break
                staged.append(indices)
                staged_keys.add(identity)
            if len(staged) != size:
                rejected = {"reason": "invalid_or_duplicate_operand_indices", "rows": answer}
                continue
            # No partially admitted page can leak into the next model call.
            entries.extend(staged)
            used.update(staged_keys)
            break
        else:
            # Repeating a broad grammar at temperature zero cannot remove a
            # prohibited pair. Switch the remaining transaction to the exact
            # conditional operand domains, not a third identical page call.
            # Retain accepted rows and do not publish any rejected page rows.
            scalar_recovery = {"reason": "page_selection_failed",
                               "rejected_page": rejected,
                               "failed_page_start": len(entries)}
    return entries


def recover_materialized_source(atom, fields, choose, *, prior_plan=None, recovery=None):
    """Produce a new, operand-first source work order before Java consumers.

    The normal route chooses Java types before data. If that route cannot
    identify a producer, invert the dependency: select concrete registered
    values first, derive their types from materialized Java, and compile the
    actual owned storage and write operations. No arbitrary Java, fake
    source IDs, or retry of the rejected mode request is involved.
    """
    if not fields or len(fields) > 256:
        return None
    fields = sorted(fields, key=lambda row: row["ref"])
    from .source_producer_values import _SCALAR_TYPES, plan_mixed_population
    # A scalar type descriptor is not a registered operand. Its actual value
    # is authored separately, under the original requirement, and validated.
    options = [*fields, *({"type": kind, "origin": "new_unverified_game_design"}
                          for kind in _SCALAR_TYPES)]
    modes = [*list(_STORAGE), *list(_NESTED)]
    if prior_plan is not None:
        modes = [prior_plan["kind"]]
    shape = choose(atom, "recover_materialized_shape", {"shape": {
        "type": "string", "enum": ["unresolved", *modes],
    }}, {"recovery_stage": "produce_missing_source",
         "rejected_storage": prior_plan, "registered_operands": fields,
         "storage_shapes": {**{k: v[0] for k, v in _STORAGE.items()},
                            **{k: "java.util.Map<K," + _STORAGE[v][0] + "<V>>"
                               for k, v in _NESTED.items()}}})["shape"]
    if shape == "unresolved":
        return None
    arity = _STORAGE["map" if shape in _NESTED else shape][2]
    chosen = []
    for slot in range(arity):
        allowed = [i for i, row in enumerate(options)
                   if prior_plan is None or row["type"] == prior_plan["types"][slot]]
        if not allowed:
            return None
        selection = choose(atom, "recover_materialized_operand_" + str(slot),
            {"operand": {"type": "integer", "enum": allowed}}, {
                "recovery_stage": "bind_concrete_source_operands",
                "shape": shape, "slot": slot, "selected_operands": chosen,
                "operand_options": [dict(index=i, **options[i]) for i in allowed],
            })["operand"]
        chosen.append(options[selection])
    types = tuple(row["type"] for row in chosen)
    plan = compile_storage(atom, shape, types, tuple(range(arity)))
    candidates = registered_population_candidates(plan, fields)
    if any(row.get("origin") == "new_unverified_game_design" for row in chosen):
        if not any("ref" in row for row in chosen):
            return None
        recovered = plan_mixed_population(atom, plan, candidates, choose,
                                          recovery=recovery)
        if recovered is None:
            return None
        recovered["recovery"] = {
            "schema": "mmm/operand-first-source-recovery-v1",
            "atomic_ref": atom["atomic_ref"],
            "source_sha256": hashlib.sha256(atom["source_text"].encode()).hexdigest(),
            "input_refs": [row["ref"] for row in chosen if "ref" in row],
            "runtime_verified": False,
        }
        return recovered
    initial = tuple(next(i for i, row in enumerate(page)
                         if row["ref"] == chosen[pos]["ref"])
                    for pos, page in enumerate(candidates))
    maximum = _registered_entry_capacity(plan, candidates)
    # Decide semantic cardinality before any entry-selection loop. Zero is
    # explicit unresolved work; no seed or arbitrary all-pairs population
    # is published merely because the model chose a storage shape.
    count = choose(atom, "recover_materialized_count", {"count": {
        "type": "integer", "enum": list(range(maximum + 1)),
    }}, {"recovery_stage": "decide_required_collection_cardinality",
         "storage": plan, "registered_operands": candidates,
         "initial_selected_indices": list(initial),
         "maximum_entry_count": maximum,
         "count_contract": "Choose the number of actual entries required by the original source obligation, including the initial selected entry. Capacity is not desired count. Use 0 if the real mapping cannot be determined.",
    })["count"]
    if count == 0:
        return None
    entries = _select_registered_entries(atom, plan, candidates, choose, count,
                                         initial=(initial,), recovery=recovery)
    plan["registered_population"] = [list(row) for row in entries]
    plan["registered_inputs"] = candidates
    plan["registered_writes"] = compile_registered_population(
        plan, candidates, plan["registered_population"])
    plan["recovery"] = {
        "schema": "mmm/operand-first-source-recovery-v1",
        "atomic_ref": atom["atomic_ref"],
        "source_sha256": hashlib.sha256(atom["source_text"].encode()).hexdigest(),
        "input_refs": [row["ref"] for row in chosen],
        "runtime_verified": False,
    }
    return plan


def _compact_registered_context(context):
    """Losslessly project large catalogues to indexed Java owner/member names.

    The host retains full reference and content-hash identities in the
    request digest and compiler input. Repeating an owner and source hash
    for every member is transport overhead, not a new semantic operand.
    """
    projected = dict(context)

    def groups(rows):
        grouped = {}
        scalars = []
        for index, row in enumerate(rows):
            if not isinstance(row, Mapping):
                return None
            slot = row.get("index", index)
            if row.get("origin") == "new_unverified_game_design":
                scalars.append({"index": slot, "type": row["type"],
                                "origin": row["origin"]})
                continue
            if not all(isinstance(row.get(k), str) for k in
                       ("owner", "name", "type", "ref", "source_hash")):
                return None
            grouped.setdefault((row["owner"], row["type"]), []).append(
                {"index": slot, "name": row["name"]})
        return {"groups": [{"owner": owner, "type": kind, "members": members}
                           for (owner, kind), members in grouped.items()],
                "scalar_options": scalars, "count": len(rows)}

    for key in ("registered_operands", "operand_options"):
        rows = projected.get(key)
        if not isinstance(rows, list) or not rows:
            continue
        if all(isinstance(row, list) for row in rows):
            pages = [groups(row) for row in rows]
            if all(page is not None for page in pages):
                projected[key] = {"indexed_slot_catalogues": pages}
        elif all(isinstance(row, Mapping) for row in rows):
            page = groups(rows)
            if page is not None:
                projected[key] = page
    return projected


def source_record_can_supply(producer, consumer):
    owner = producer.get("source_requirement_id")
    target = consumer.get("source_requirement_id")
    return bool(owner and target and (owner == target or consumer.get("binding_requirement") == owner))


def plan_source_dependency_graph(router, atoms, prerequisites, *, symbols=None, recovery=None,
                                 atom_api_catalogue=None):
    """Choose the real effect endpoints before allocating any collection.

    Worksheet position is not a dependency. First classify all original
    obligations, then bind collection outputs to native effect endpoints.
    The host computes the lifecycle order from those exact edges, while
    retaining native effect order. Unresolved work is never converted into
    an unrelated registered-value table.
    """
    from .fixed_template_generation import _validate_native_arguments
    from .runtime_registry_projection import _fields
    from .generation_source_recovery import SourceDependencyFailure
    atoms = list(atoms)
    if len({atom["atomic_ref"] for atom in atoms}) != len(atoms):
        raise ValueError("SOURCE_PRODUCER_WORK_GRAPH_INVALID")
    fields = _fields(prerequisites)
    planned = {}
    catalogues = {}
    # An inspected inventory is authority to AUTHOR a new implementation,
    # not evidence that a shortlist already contains that implementation.
    # A missing/rejected edge must never turn a consumer into a collection.
    can_author = any(isinstance(row, Mapping) and row.get("kind") == "CLASS"
                     and row.get("provenance") != "construction_plan"
                     for row in (symbols or {}).values())

    def catalogue_for(atom):
        ref = atom["atomic_ref"]
        if ref not in catalogues:
            catalogues[ref] = producer_operation_catalog(
                atom, fields, symbols, atom_api_catalogue=atom_api_catalogue)
        return catalogues[ref]

    def ask(atom, action, properties, context):
        schema = {"type": "object", "properties": properties,
                  "required": list(properties), "additionalProperties": False}
        payload = {"source_atom": atom, **context}
        from .generation_source_recovery import source_recovery_for_atom
        intent = source_recovery_for_atom(recovery, atom["atomic_ref"])
        if intent is not None:
            payload["previous_source_failure"] = intent
        digest = hashlib.sha256(json.dumps([payload, schema], sort_keys=True,
            ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()[:20]
        row = router.generate_structured_data("coder", [
            {"role": "system", "content": (
                "Select the responsibility of this source work, not a pre-existing implementation. "
                "An authored_operation is a work order to create checked code, including new "
                "owner-local fields and helpers; it does not require an existing API implementing "
                "the whole feature. A data output must supply data to a real other obligation. "
                "source_required defers the representation of that output to the typed ABI stage. "
                "A shortlist of inspected methods is not the limit of the live compiler. "
                "Do not reject a role merely because its implementation has not been written. "
                "Select unresolved only when no offered work order can represent the duty. "
                "Use only offered IDs.")},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False,
                                                 separators=(",", ":"))},
        ], data_name="source_dependency_" + action + "_" + digest, parameters=schema)
        return _validate_native_arguments(row, schema)

    def same_owner_candidates(pos):
        atom = atoms[pos]
        return [{"index": i, "atomic_ref": row["atomic_ref"],
                 "source_text": row["source_text"],
                 "responsibility": row.get("responsibility", row["source_text"])}
                for i, row in enumerate(atoms) if i != pos
                and source_record_can_supply(atom["record"], row["record"])]

    # Make all role decisions before resolving any producer/consumer edge.
    # A consumer can occur BEFORE its producer in the original worksheet.
    deferred_roles = []
    for pos, atom in enumerate(atoms):
        if atom.get("presentation_recipients"):
            # The transport has already allocated an exact client consumer.
            # This atom implements the activation/connection, not a new data store.
            if atom.get("execution_side") not in (None, "CLIENT"):
                raise ValueError("SOURCE_PRESENTATION_RECIPIENT_SIDE_INVALID")
            planned[atom["atomic_ref"]] = {"mode": "authored_operation"}
            continue
        evidence = (atom_api_catalogue or {}).get(atom["atomic_ref"], {})
        work = evidence.get("source_operation_work")
        if work is not None:
            from .source_platform_member_units import structured_source_sync
            exact = structured_source_sync(atom["record"], atom["record_ref"])
            if (exact is None or any(work.get(key) != value for key, value in exact.items())):
                raise ValueError("SOURCE_OPERATION_WORK_IDENTITY_DRIFT")
            # A structured operation already declares a real trigger and
            # recipients. Its job is to AUTHOR an implementation; it does
            # not need a fictional preexisting consumer or collection mode.
            planned[atom["atomic_ref"]] = {"mode": "authored_operation"}
            continue
        candidates = same_owner_candidates(pos)
        catalogue = catalogue_for(atom)
        callable_evidence = any(row.get("kind") in {"METHOD", "CONSTRUCTOR"}
                                for row in catalogue["inspected_native_operations"])
        # Every live-host effect uses the same checked body/declaration
        # compiler. API evidence guides that work, not a different effect ABI.
        modes = ["unresolved"]
        if can_author:
            modes.append("authored_operation")
        elif callable_evidence:
            modes.extend(("native_operation", "authored_operation"))
        else:
            # Catalogue-free isolated callers retain their explicit native
            # selection; it is still not an implementation receipt.
            modes.append("native_operation")
        if candidates:
            modes.extend(("source_required", *_STORAGE, *_NESTED))
            if can_author:
                modes.append("scalar")
        context = _compact_registered_context({
            "same_requirement_obligations": candidates,
            "available_types": list(enumerate(storage_types(fields))),
            "live_typed_authoring_available": can_author,
            "route_contracts": {
                "authored_operation": "Create checked fields/helpers and executable code for this owned operation; no existing whole-feature method is needed.",
                "source_required": "Create a real typed output used by another obligation; decide its representation and population later.",
                "storage_shapes": {**{k: v[0] for k, v in _STORAGE.items()},
                    **{k: "java.util.Map<K," + _STORAGE[v][0] + "<V>>" for k, v in _NESTED.items()},
                    "scalar": "one immutable value"},
                "unresolved": "No offered work order represents the obligation, not just a missing implementation or undecided type.",
            },
            **catalogue,
        })
        mode = ask(atom, "mode", {"mode": {"type": "string", "enum": modes}}, context)["mode"]
        if mode == "unresolved":
            if not can_author:
                raise SourceDependencyFailure("SOURCE_PRODUCER_ROUTE_UNRESOLVED",
                    atomic_ref=atom["atomic_ref"], detail="No executable source role selected")
            # The first decision combines the semantic role and representation.
            # In a real typed compiler, postpone that ambiguity until other
            # obligations have been classified. No storage or effect is admitted.
            deferred_roles.append(pos)
        planned[atom["atomic_ref"]] = {"mode": mode}
    for pos in deferred_roles:
        atom = atoms[pos]
        peers = [{**row, "selected_mode": planned[row["atomic_ref"]]["mode"]}
                 for row in same_owner_candidates(pos)]
        roles = ["author_operation", "unresolved"]
        if peers:
            roles.insert(1, "produce_output")
        role = ask(atom, "resolve_work_role", {"role": {"type": "string", "enum": roles}}, {
            "previous_mode": "unresolved",
            "decision_scope": "semantic work role only; do not decide Java types, collection shape, API symbol or population yet",
            "role_contracts": {
                "author_operation": "Create the actual owned behavior with checked local declarations and typed operations; no existing whole-feature API is required.",
                "produce_output": "Create a real data producer for an independently owned consumer below; bind the exact consumer and type in later stages.",
                "unresolved": "Neither checked operation nor a real output/consumer relationship represents the original obligation.",
            },
            "classified_same_requirement_obligations": peers,
            "live_typed_authoring_available": True,
        })["role"]
        if role == "unresolved":
            raise SourceDependencyFailure("SOURCE_PRODUCER_ROUTE_UNRESOLVED",
                atomic_ref=atom["atomic_ref"],
                detail="No executable role after separating implementation from output representation")
        planned[atom["atomic_ref"]] = {"mode": {
            "author_operation": "authored_operation", "produce_output": "source_required",
        }[role]}
    # An output may feed another checked producer, not only the final
    # effect. Every admitted edge is same-requirement and cannot introduce
    # a cycle. The final DAG still has to reach an actual effect.
    def would_cycle(source, target):
        visited = {source}
        while target is not None:
            if target in visited:
                return True
            visited.add(target)
            target = planned[target].get("consumer_atomic_ref")
        return False

    # Attach downstream outputs first. An unbound producer is not yet a
    # valid consumer: choosing it can strand a chain with no effect endpoint.
    reachable = {ref for ref, route in planned.items() if route["mode"] in _EFFECT_MODES}
    pending = [pos for pos, atom in enumerate(atoms) if atom["atomic_ref"] not in reachable]
    while pending:
        def available_consumer(row):
            ref = row["atomic_ref"]
            return ref in reachable and (can_author or planned[ref]["mode"] in _EFFECT_MODES)
        pos = next((index for index in pending if any(
            available_consumer(row) for row in same_owner_candidates(index))), None)
        if pos is None:
            atom = atoms[pending[0]]
            raise SourceDependencyFailure("SOURCE_PRODUCER_ROUTE_UNRESOLVED",
                atomic_ref=atom["atomic_ref"], detail="No reachable authored effect for remaining output chain")
        pending.remove(pos)
        atom = atoms[pos]
        route = planned[atom["atomic_ref"]]
        # Preserve choices among downstream operations that are already
        # connected to a real terminal. No retry or speculative cycle.
        candidates = [row for row in same_owner_candidates(pos)
                      if available_consumer(row)
                      and not would_cycle(atom["atomic_ref"], row["atomic_ref"])]
        if not candidates:
            raise SourceDependencyFailure("SOURCE_PRODUCER_ROUTE_UNRESOLVED",
                atomic_ref=atom["atomic_ref"], detail="No independently planned consumer accepts the output")
        # Bind the already selected output role to an actual consumer.
        # Rejecting an edge is not authority to change the output into an effect.
        consumers = [
            {**row, "mode": planned[row["atomic_ref"]]["mode"],
             "inspected_native_operations": catalogue_for(
                 atoms[row["index"]])["inspected_native_operations"]}
            for row in candidates
        ]
        chosen = ask(atom, "consumer", {"consumer_index": {
            "type": "integer", "enum": [-1, *[row["index"] for row in candidates]]}}, {
            "collection_kind": route["mode"], "candidate_effect_consumers": consumers,
            "consumer_contract": (
                "Select only an operation that actually consumes this original obligation's "
                "owned output. Another typed producer may transform it into its own output "
                "before an eventual effect. An authored operation is an unimplemented work "
                "order, not an existing callable. Use -1 if no offered edge is semantically valid."
            ),
        })["consumer_index"]
        if chosen == -1:
            raise SourceDependencyFailure("SOURCE_PRODUCER_ROUTE_UNRESOLVED",
                atomic_ref=atom["atomic_ref"],
                detail="Rejected output edges: " + ", ".join(row["atomic_ref"] for row in candidates))
        route["consumer_atomic_ref"] = atoms[chosen]["atomic_ref"]
        reachable.add(atom["atomic_ref"])
    source_dependency_order(atoms, planned)
    return planned


def source_dependency_order(atoms, graph):
    """Stable, exact topological lifecycle order, independent of row order."""
    import heapq
    refs = [atom["atomic_ref"] for atom in atoms]
    if (len(set(refs)) != len(refs) or not isinstance(graph, Mapping)
            or set(graph) != set(refs)):
        raise ValueError("SOURCE_PRODUCER_WORK_GRAPH_INVALID")
    by_ref = dict(zip(refs, atoms, strict=True))
    positions = {ref: i for i, ref in enumerate(refs)}
    dependencies = {ref: set() for ref in refs}
    previous_effect = None
    for ref in refs:
        route = graph[ref]
        if not isinstance(route, Mapping):
            raise ValueError("SOURCE_PRODUCER_WORK_GRAPH_INVALID")
        mode = route.get("mode")
        target = route.get("consumer_atomic_ref")
        if mode in _EFFECT_MODES:
            if target is not None:
                raise ValueError("SOURCE_PRODUCER_CONSUMER_ROUTE_INVALID")
            # Do not reorder original externally observable effects.
            if previous_effect is not None:
                dependencies[ref].add(previous_effect)
            previous_effect = ref
            continue
        requirement = by_ref[ref]["record"].get("source_requirement_id")
        if (mode not in _STORAGE and mode not in _NESTED and mode not in {"source_required", "scalar"}
                or target not in by_ref or target == ref or not requirement
                or not source_record_can_supply(by_ref[ref]["record"], by_ref[target]["record"])
                or graph[target].get("mode") not in _MODES):
            raise ValueError("SOURCE_PRODUCER_CONSUMER_ROUTE_INVALID")
        dependencies[target].add(ref)
    consumers = {ref: [] for ref in refs}
    indegree = {ref: len(deps) for ref, deps in dependencies.items()}
    for ref, deps in dependencies.items():
        for dependency in deps:
            consumers[dependency].append(ref)
    ready = [(positions[ref], ref) for ref in refs if not indegree[ref]]
    heapq.heapify(ready)
    ordered = []
    while ready:
        _, ref = heapq.heappop(ready)
        ordered.append(by_ref[ref])
        for target in consumers[ref]:
            indegree[target] -= 1
            if not indegree[target]:
                heapq.heappush(ready, (positions[target], target))
    if len(ordered) != len(refs):
        raise ValueError("SOURCE_PRODUCER_DEPENDENCY_CYCLE")
    return ordered



def plan_source_producer(router, unit, prerequisites, *, symbols=None, recovery=None,
                         prior_outputs=(), source_obligations=(), dependency_graph=None,
                         atom_api_catalogue=None):
    """Plan each original atomic output before any Java declaration/body.

    A model selects a concrete executable storage ABI or a native effect.
    It cannot invent fields/types/initializers, or substitute a new source
    when the necessary representation is missing. The decisions are scoped
    to the original record identity; no feature vocabulary drives routing.
    """
    from .fixed_template_generation import _validate_native_arguments
    from .runtime_registry_projection import _fields
    from .source_owned_producers import bind_source_producer_declaration
    from .generation_source_recovery import SourceDependencyFailure

    producer = unit.get("host_source_producer")
    if not isinstance(producer, Mapping):
        raise ValueError("SOURCE_PRODUCER_OWNER_METADATA_REQUIRED")
    fields = _fields(prerequisites)
    types = storage_types(fields)
    plans = []
    methods = {}
    can_author = any(isinstance(row, Mapping) and row.get("kind") == "CLASS"
                     and row.get("provenance") != "construction_plan"
                     for row in (symbols or {}).values())
    # Record order is host-owned. The complete same-requirement work graph,
    # not only an isolated clause, determines which output has a consumer.
    atoms = producer["atoms"]
    obligation_rows = list(source_obligations) or atoms
    by_ref = {row["atomic_ref"]: i for i, row in enumerate(obligation_rows)}
    if len(by_ref) != len(obligation_rows) or any(atom["atomic_ref"] not in by_ref for atom in atoms):
        raise ValueError("SOURCE_PRODUCER_WORK_GRAPH_INVALID")
    atom_by_ref = {row["atomic_ref"]: row for row in obligation_rows}

    def same_requirement(left, right):
        return source_record_can_supply(left["record"], right["record"])

    def output_summary(plan, owner):
        original = atom_by_ref[plan["atomic_ref"]]
        return {**_output_abi_summary(plan), "owner": owner,
                "source_definition": original.get("responsibility") or original["source_text"],
                "source_requirement_id": original["record"].get("source_requirement_id")}

    def earlier_outputs(atom):
        current = by_ref[atom["atomic_ref"]]
        return [output_summary(plan, owner) for owner, plan in
                [*prior_outputs, *((unit["name"], plan) for plan in plans)]
                if plan["atomic_ref"] in by_ref and by_ref[plan["atomic_ref"]] < current
                and same_requirement(atom_by_ref[plan["atomic_ref"]], atom)
                and (dependency_graph is None
                     or plan.get("consumer_atomic_ref") == atom["atomic_ref"])]

    def later_obligations(atom):
        current = by_ref[atom["atomic_ref"]]
        return [{"atomic_ref": row["atomic_ref"], "source_text": row["source_text"],
                 "responsibility": row.get("responsibility") or row["source_text"]}
                for row in obligation_rows[current + 1:] if same_requirement(atom, row)]

    def recovery_for(atom):
        from .generation_source_recovery import source_recovery_for_atom
        return source_recovery_for_atom(recovery, atom["atomic_ref"])

    def choose(atom, action, props, context):
        schema = {"type": "object", "properties": props,
                  "required": list(props), "additionalProperties": False}
        payload = {
            "protocol": "mmm/typed-source-producer-v1",
            "source_record": producer["record"], "source_atom": atom,
            "existing_output_contracts": earlier_outputs(atom),
            "downstream_source_obligations": later_obligations(atom),
            **context,
        }
        if dependency_graph is not None:
            route = dependency_graph[atom["atomic_ref"]]
            target = route.get("consumer_atomic_ref")
            if target is not None:
                consumer = atom_by_ref[target]
                payload["selected_consumer_contract"] = {
                    "atomic_ref": target,
                    "responsibility": consumer.get("responsibility", consumer["source_text"]),
                    "record": consumer["record"],
                    "inspected_native_operations": (
                        (atom_api_catalogue or {}).get(target, {}).get("target_api", ())
                    ),
                }
        intent = recovery_for(atom)
        if intent is not None:
            payload["previous_source_failure"] = intent
        # Bind the exact full host input BEFORE model-facing compaction.
        digest = hashlib.sha256(json.dumps(
            [payload, schema], ensure_ascii=False, sort_keys=True,
            separators=(",", ":")).encode()).hexdigest()[:20]
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if len(encoded.encode("utf-8")) > 12288:
            payload = _compact_registered_context(payload)
            # The original source record remains complete in source_record.
            # Avoid duplicating that same record in the atomic span.
            if payload["source_atom"].get("record") == payload["source_record"]:
                payload["source_atom"] = {k: v for k, v in payload["source_atom"].items()
                                          if k != "record"}
            encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        result = router.generate_structured_data(
            "coder", [
                {"role": "system", "content": (
                    "Select the typed source operation contract. Native operation "
                    "requires a real inspected external effect, not a generic "
                    "initializer. Choose a collection only for an actual required "
                    "owned output; its elements/keys must use the supplied type IDs. "
                    "Use source_required when no supported contract represents "
                    "the original source obligation. No Java source or invented types."
                )},
                {"role": "user", "content": encoded},
            ], data_name="source_producer_abi_" + action + "_" + digest,
            parameters=schema)
        return _validate_native_arguments(result, schema)

    for atom in producer["atoms"]:
        route = dependency_graph.get(atom["atomic_ref"]) if dependency_graph is not None else None
        if dependency_graph is not None and (not isinstance(route, Mapping)
                or route.get("mode") not in _MODES):
            raise SourceDependencyFailure("SOURCE_PRODUCER_ABI_UNRESOLVED",
                                          atomic_ref=atom["atomic_ref"])
        if route is not None and route["mode"] in _EFFECT_MODES:
            # Effects have no storage output to plan. Do not scan or limit
            # unrelated registered operands before authoring their real body.
            continue
        catalogue = producer_operation_catalog(atom, fields, symbols,
                                               atom_api_catalogue=atom_api_catalogue)
        mode = route["mode"] if route is not None else choose(atom, "mode", {"mode": {"type": "string",
                      "enum": [mode for mode in _MODES if mode not in {"authored_operation", "scalar"}]}}, {
                          "storage_shapes": {**{k: v[0] for k, v in _STORAGE.items()},
                              **{k: "java.util.Map<K," + _STORAGE[v][0] + "<V>>"
                                 for k, v in _NESTED.items()}},
                          "available_types": list(enumerate(types)),
                          **catalogue,
                      })["mode"]
        # A registered constant population cannot discharge an incoming
        # producer dependency. Preserve the exact incoming ABI and require
        # a checked transformation body, not unrelated catalogue entries.
        incoming = [p for _, p in [*prior_outputs, *((unit["name"], p) for p in plans)]
                    if p.get("consumer_atomic_ref") == atom["atomic_ref"]]
        needs_typed_population = bool(incoming)
        if mode == "source_required":
            target = route.get("consumer_atomic_ref") if route is not None else None
            if route is not None and (
                    target not in by_ref or by_ref[target] <= by_ref[atom["atomic_ref"]]
                    or not same_requirement(atom, atom_by_ref[target])
                    or dependency_graph.get(target, {}).get("mode") not in _MODES):
                raise ValueError("SOURCE_PRODUCER_CONSUMER_ROUTE_INVALID")
            previous = recovery_for(atom)
            prior_codes = {row["code"] for row in (
                [*previous.get("previous_failures", ()), previous] if previous else [])}
            # After a registered-source failure use a different backend,
            # not another selection of registered values which do not exist.
            recovered = None
            if not incoming and not (can_author and target and prior_codes & {
                    "SOURCE_PRODUCER_ABI_UNRESOLVED", "SOURCE_STORAGE_POPULATION_UNRESOLVED"}):
                try:
                    recovered = recover_materialized_source(atom, fields, choose,
                                                            recovery=previous)
                except SourceDependencyFailure as failure:
                    if (not can_author or not target
                            or failure.atomic_ref != atom["atomic_ref"]
                            or failure.code != "SOURCE_STORAGE_POPULATION_UNRESOLVED"):
                        raise
            if recovered is not None:
                if target is not None:
                    recovered["consumer_atomic_ref"] = target
                plans.append(recovered)
                methods[atom["method"]] = recovered
                continue
            if not can_author or target is None:
                raise SourceDependencyFailure("SOURCE_PRODUCER_ABI_UNRESOLVED", atomic_ref=atom["atomic_ref"])
            # A data-producing operation may be implemented from the live
            # API or checked owner-local helpers even with no registered
            # operands. Decide the output ABI independently of population.
            # Never force a collection onto a scalar/unknown obligation.
            mode = choose(atom, "checked_output_shape", {"shape": {
                "type": "string", "enum": ["unresolved", *_STORAGE, *_NESTED, "scalar"],
            }}, {"source_work": "author_real_typed_producer_body",
                 "output_contract": "Choose a collection or immutable scalar shape only when the original obligation and exact consumer require it. The producer body must create actual data from verified inputs; a selected shape is not a populated result.",
                 "available_types": list(enumerate(types)),
                 **catalogue})["shape"]
            if mode == "unresolved":
                raise SourceDependencyFailure("SOURCE_PRODUCER_ABI_UNRESOLVED",
                    atomic_ref=atom["atomic_ref"], detail="No checked output ABI represents the original obligation")
            needs_typed_population = True
        if mode in _EFFECT_MODES:
            continue
        if mode == "scalar":
            if not can_author or route is None:
                raise SourceDependencyFailure("SOURCE_PRODUCER_ABI_UNRESOLVED",
                                              atomic_ref=atom["atomic_ref"])
            needs_typed_population = True
            selected_types = _VALUE_TYPES
            count = 1
        else:
            selected_types = types
            if len(selected_types) > 256:
                raise ValueError("SOURCE_STORAGE_TYPE_CATALOGUE_REQUIRES_DECOMPOSITION")
            count = _STORAGE["map" if mode in _NESTED else mode][2]
        selected = []
        for index in range(count):
            selected.append(choose(atom, "type_" + str(index), {
                "type_index": {"type": "integer", "enum": list(range(len(selected_types)))},
            }, {"storage_kind": mode, "type_slot": index,
                "selected_type_indices": selected,
                "available_types": list(enumerate(selected_types)),
                **catalogue})["type_index"])
        plan = compile_storage(atom, mode, selected_types, selected)
        if route is not None:
            target = route.get("consumer_atomic_ref")
            if (target not in by_ref or by_ref[target] <= by_ref[atom["atomic_ref"]]
                    or not same_requirement(atom, atom_by_ref[target])
                    or dependency_graph.get(target, {}).get("mode") not in _MODES):
                raise ValueError("SOURCE_PRODUCER_CONSUMER_ROUTE_INVALID")
            plan["consumer_atomic_ref"] = target
        # Storage ABI and the selected consumer are already fixed. A failed
        # catalogue population is a new checked implementation task, not a
        # reason to invent entries, discard the reader, or abort this graph.
        # This route is allowed only in actual host graph production with an
        # inspected target inventory. Isolated/legacy callers still fail closed.
        can_author_population = (can_author and route is not None and
            bool(plan.get("consumer_atomic_ref")))
        typed_plan = {**plan}

        def checked_population_work(failure):
            if (not can_author_population or
                    failure.code != "SOURCE_STORAGE_POPULATION_UNRESOLVED" or
                    failure.atomic_ref != atom["atomic_ref"]):
                raise failure
            # No registered/mixed entry list or write receipt survives the
            # failed attempt. The ordinary typed member compiler must emit
            # real writes to this exact field, and storage/consumer proof and
            # javac must still pass before publication.
            return {**typed_plan, "population_authoring_work": {
                "atomic_ref": atom["atomic_ref"],
                "required_source_text": atom["source_text"],
                "reason": failure.code,
                "consumer_atomic_ref": typed_plan["consumer_atomic_ref"],
                "runtime_verified": False,
            }}

        previous = recovery_for(atom)
        if needs_typed_population or (can_author_population and previous and any(
                row.get("code") == "SOURCE_STORAGE_POPULATION_UNRESOLVED"
                for row in [*previous.get("previous_failures", ()), previous])):
            plan = checked_population_work(SourceDependencyFailure(
                "SOURCE_STORAGE_POPULATION_UNRESOLVED", atomic_ref=atom["atomic_ref"]))
        else:
            try:
                candidates = registered_population_candidates(plan, fields)
                # When every slot can be populated from real registered values, let
                # the model choose exact input identities rather than generate Java.
                # Arbitrary runtime-derived/literal inputs retain native source work.
                if all(candidates) and all(len(page) <= 256 for page in candidates):
                    population = choose(atom, "population", {"population": {
                        "type": "string", "enum": ["registered_values", "native_operation", "source_required"],
                    }}, {"storage": plan, "registered_operands": candidates})["population"]
                    if population == "source_required":
                        if can_author_population:
                            # This ABI is fixed and the registered backend was
                            # explicitly rejected. Author the checked producer
                            # now; do not reselect the same shape and operands.
                            raise SourceDependencyFailure("SOURCE_STORAGE_POPULATION_UNRESOLVED",
                                                          atomic_ref=atom["atomic_ref"])
                        recovered = recover_materialized_source(atom, fields, choose, prior_plan=plan,
                                                                recovery=recovery_for(atom))
                        if recovered is None:
                            raise SourceDependencyFailure("SOURCE_STORAGE_POPULATION_UNRESOLVED", atomic_ref=atom["atomic_ref"])
                        if route is not None:
                            recovered["consumer_atomic_ref"] = route["consumer_atomic_ref"]
                        plans.append(recovered)
                        methods[atom["method"]] = recovered
                        continue
                    if population == "registered_values":
                        maximum = _registered_entry_capacity(plan, candidates)
                        count = choose(atom, "entry_count", {"count": {
                            "type": "integer", "enum": list(range(maximum + 1)),
                        }}, {"storage": plan, "registered_operands": candidates,
                             "maximum_entry_count": maximum,
                             "count_contract": "Choose only the entries required by the source obligation, not the capacity. Use 0 if no actual mapping can be determined.",
                        })["count"]
                        if count == 0:
                            raise SourceDependencyFailure("SOURCE_STORAGE_POPULATION_UNRESOLVED",
                                                          atomic_ref=atom["atomic_ref"])
                        entries = _select_registered_entries(atom, plan, candidates, choose, count,
                                                             recovery=recovery_for(atom))
                        plan["registered_population"] = entries
                        plan["registered_inputs"] = candidates
                        plan["registered_writes"] = compile_registered_population(plan, candidates, entries)
                elif not all(candidates):
                    from .source_producer_values import mixed_population_supported, plan_mixed_population
                    if mixed_population_supported(atom, plan, candidates):
                        mode = choose(atom, "mixed_population", {"population": {
                            "type": "string",
                            "enum": ["typed_design_values", "native_operation", "source_required"],
                        }}, {"storage": plan, "registered_operands": candidates,
                              "scalar_origin": "new_unverified_game_design"})["population"]
                        if mode == "typed_design_values":
                            plan = plan_mixed_population(atom, plan, candidates, choose,
                                                         recovery=recovery_for(atom))
                        elif mode == "source_required":
                            if can_author_population:
                                raise SourceDependencyFailure("SOURCE_STORAGE_POPULATION_UNRESOLVED",
                                                              atomic_ref=atom["atomic_ref"])
                            recovered = recover_materialized_source(atom, fields, choose, prior_plan=plan,
                                                                recovery=recovery_for(atom))
                            if recovered is None:
                                raise SourceDependencyFailure("SOURCE_STORAGE_POPULATION_UNRESOLVED", atomic_ref=atom["atomic_ref"])
                            plan = recovered
            except SourceDependencyFailure as failure:
                plan = checked_population_work(failure)
        if route is not None:
            plan["consumer_atomic_ref"] = route["consumer_atomic_ref"]
        plans.append(plan)
        methods[atom["method"]] = plan
    parts = bind_source_producer_declaration(unit, {
        "visibility": "private", "static": True,
        "superclass": "", "interfaces": [], "constructors": [],
        "fields": [storage_field(plan) for plan in plans],
        "methods": [],
    })
    for method in parts["methods"]:
        if method["name"] in methods:
            method["host_storage_write"] = methods[method["name"]]
    parts["methods"].extend(storage_reader(plan) for plan in plans)
    return parts


def plan_source_producers(router, units, prerequisites, *, ordered_atoms, dependency_graph,
                          symbols=None, recovery=None, atom_api_catalogue=None):
    """Materialize ABI plans in atom order, then assemble their owner types."""
    from .source_owned_producers import bind_source_producer_declaration
    owners = {}
    originals = {}
    for unit in units:
        for atom in unit["host_source_producer"]["atoms"]:
            ref = atom["atomic_ref"]
            if ref in owners:
                raise ValueError("SOURCE_PRODUCER_WORK_GRAPH_INVALID")
            owners[ref] = unit
            originals[ref] = atom
    ordered_atoms = list(ordered_atoms)
    if len(ordered_atoms) != len(owners) or {
            atom["atomic_ref"] for atom in ordered_atoms} != set(owners):
        raise ValueError("SOURCE_PRODUCER_WORK_GRAPH_INVALID")
    for atom in ordered_atoms:
        original = originals[atom["atomic_ref"]]
        # Optional authoring evidence may be attached to a work order, but
        # its original source identity, responsibility and execution side
        # cannot be rewritten between graph planning and ABI lowering.
        if any(atom.get(key) != original.get(key) for key in (
                "record_ref", "source_text", "record", "responsibility", "method",
                "route", "execution_side")):
            raise ValueError("SOURCE_PRODUCER_WORK_GRAPH_ATOM_DRIFT: " + atom["atomic_ref"])
    if source_dependency_order(ordered_atoms, dependency_graph) != ordered_atoms:
        raise ValueError("SOURCE_PRODUCER_WORK_GRAPH_ORDER_DRIFT")
    plans = {unit["name"]: [] for unit in units}
    prior_outputs = []
    for atom in ordered_atoms:
        unit = owners[atom["atomic_ref"]]
        scoped = {**unit, "host_source_producer": {
            **unit["host_source_producer"], "atoms": [atom],
        }}
        declared = plan_source_producer(
            router, scoped, prerequisites, symbols=symbols, recovery=recovery,
            prior_outputs=prior_outputs, source_obligations=ordered_atoms,
            dependency_graph=dependency_graph, atom_api_catalogue=atom_api_catalogue)
        outputs = [method["host_storage_reader"] for method in declared["methods"]
                   if method.get("host_storage_reader")]
        route = dependency_graph[atom["atomic_ref"]]
        if route["mode"] in _EFFECT_MODES:
            if outputs:
                raise ValueError("SOURCE_PRODUCER_EFFECT_OUTPUT_DRIFT: " + atom["atomic_ref"])
        elif (len(outputs) != 1
                or outputs[0].get("atomic_ref") != atom["atomic_ref"]
                or outputs[0].get("method") != atom["method"]
                or outputs[0].get("consumer_atomic_ref") != route.get("consumer_atomic_ref")
                or (route["mode"] != "source_required" and outputs[0].get("kind") != route["mode"])):
            raise ValueError("SOURCE_PRODUCER_OUTPUT_ABI_DRIFT: " + atom["atomic_ref"])
        for plan in outputs:
            plans[unit["name"]].append(plan)
            prior_outputs.append((unit["name"], plan))
    declarations = {}
    for unit in units:
        owned = plans[unit["name"]]
        by_method = {plan["method"]: plan for plan in owned}
        parts = bind_source_producer_declaration(unit, {
            "visibility": "private", "static": True, "superclass": "",
            "interfaces": [], "constructors": [],
            "fields": [storage_field(plan) for plan in owned], "methods": [],
        })
        for method in parts["methods"]:
            if method["name"] in by_method:
                method["host_storage_write"] = by_method[method["name"]]
        parts["methods"].extend(storage_reader(plan) for plan in owned)
        declarations[unit["name"]] = parts
    return declarations


def project_owned_members(members, *, owner, signature, readers=(), storage=None):
    """Only the current writer may access its mutable storage field.

    All other owned storage crosses an exact earlier immutable reader ABI,
    including when two distinct producer methods share the same Java class.
    """
    allowed = {(r["owner"], r["name"], r["signature"]) for r in readers}
    field = storage.get("field") if isinstance(storage, Mapping) else None
    result = []
    for item in members:
        if not isinstance(item, Mapping):
            continue
        name = str(item.get("name") or "")
        kind = item.get("kind")
        same_owner = bool(owner and item.get("owner") == owner)
        if name.startswith("__mmmSyncSeen"):
            continue
        if kind == "field" and name.startswith(_FIELD_PREFIX):
            if same_owner and name == field:
                result.append(item)
            continue
        if kind == "method" and re.fullmatch(_READER_PREFIX + r"[a-f0-9]{20}", name):
            if (item.get("owner"), name, item.get("signature")) in allowed:
                result.append(item)
            continue
        is_current = (str(item.get("signature") or "") == signature
                      and (not owner or same_owner))
        is_owned_member = (same_owner and (
            kind == "field" or (kind == "method" and (
                name.startswith(_READER_PREFIX)
                or item.get("source_owner_auxiliary") is True))))
        is_reader = (kind == "method" and
                     (item.get("owner"), name, item.get("signature")) in allowed)
        if is_current or is_owned_member or is_reader:
            result.append(item)
    return result


def _constant_java_truth(raw, node):
    from .java_region_parser import _text
    if node is None:
        return None
    if node.type == "parenthesized_expression" and len(node.named_children) == 1:
        return _constant_java_truth(raw, node.named_children[0])
    if node.type == "true":
        return True
    if node.type == "false":
        return False
    if node.type == "unary_expression":
        operator = node.child_by_field_name("operator")
        operand = node.child_by_field_name("operand")
        if operator is not None and _text(raw, operator) == "!":
            value = _constant_java_truth(raw, operand)
            return None if value is None else not value
    if node.type == "binary_expression":
        operator = node.child_by_field_name("operator")
        op = _text(raw, operator) if operator is not None else ""
        left = _constant_java_truth(raw, node.child_by_field_name("left"))
        right = _constant_java_truth(raw, node.child_by_field_name("right"))
        if op == "&&":
            if left is False or right is False:
                return False
            if left is True and right is True:
                return True
        if op == "||":
            if left is True or right is True:
                return True
            if left is False and right is False:
                return False
    return None


def verify_storage_write(body, plan, owner):
    """Prove an admitted body reaches its exact allocated field.

    The final Java compiler still checks actual argument types. A lifecycle
    call, local collection mutation or another atom's field is not a write
    to this source output. Reject local shadowing of the host-owned slot.
    """
    from .java_region_parser import _parse, _text
    field = plan["field"]
    if not _IDENTIFIER.fullmatch(field) or not _IDENTIFIER.fullmatch(owner):
        raise ValueError("SOURCE_STORAGE_OWNER_INVALID")
    if plan["kind"] == "scalar":
        return _verify_scalar_write(body, plan, owner)
    methods = {
        "list": {"add": (1, 2), "addAll": (1, 2)},
        "set": {"add": (1,), "addAll": (1,)},
        "map": {"put": (2,), "putAll": (1,), "putIfAbsent": (2,)},
        "map_list": {}, "map_set": {},
    }[plan["kind"]]
    raw, tree = _parse("class MmmSourceStorage { void f() {\n" + body + "\n} }")
    method = tree.named_children[0].child_by_field_name("body").named_children[0]
    root = method.child_by_field_name("body")
    def field_reference(node):
        return (node is not None and node.type in {"identifier", "field_access"}
                and _without_space(_text(raw, node)) in {field, owner + "." + field})

    def empty_collection(node):
        # These exact expressions construct no elements. Do not treat the
        # mere presence of a bulk mutation as evidence of populated storage.
        if node is None:
            return False
        if node.type == "object_creation_expression":
            args = node.child_by_field_name("arguments")
            return args is not None and not args.named_children
        if node.type != "method_invocation":
            return False
        receiver = node.child_by_field_name("object")
        name = node.child_by_field_name("name")
        args = node.child_by_field_name("arguments")
        if receiver is None or name is None or args is None or args.named_children:
            return False
        return (_text(raw, receiver) in {
            "java.util.List", "List", "java.util.Set", "Set", "java.util.Map", "Map",
            "java.util.Collections", "Collections", "java.util.Arrays", "Arrays",
        } and _text(raw, name) in {
            "of", "ofEntries", "asList", "emptyList", "emptySet", "emptyMap",
        })

    nodes = [root]
    while nodes:
        node = nodes.pop()
        if node.type in {"variable_declarator", "formal_parameter", "catch_formal_parameter"}:
            name = node.child_by_field_name("name")
            if name is not None and _text(raw, name) == field:
                raise ValueError("SOURCE_STORAGE_FIELD_SHADOWED: " + field)
        if node.type == "enhanced_for_statement":
            name = node.child_by_field_name("name")
            if name is not None and _text(raw, name) == field:
                raise ValueError("SOURCE_STORAGE_FIELD_SHADOWED: " + field)
        if field_reference(node):
            parent = node.parent
            # The producer's mutable field must never escape through a local
            # alias, return, callback argument or another object's field.
            # Fully-qualified occurrences are checked at their parent access.
            if (node.type == "identifier" and parent is not None
                    and parent.type == "field_access"
                    and field_reference(parent)):
                pass
            elif (parent is None or parent.type != "method_invocation"
                  or parent.child_by_field_name("object") != node):
                raise ValueError("SOURCE_STORAGE_MUTABLE_SLOT_ESCAPE: " + field)
            else:
                call_name = parent.child_by_field_name("name")
                allowed = set(methods) | {"size", "isEmpty", "contains", "containsKey",
                                           "containsValue"}
                if plan["kind"] in _NESTED:
                    allowed.add("computeIfAbsent")
                if call_name is None or _text(raw, call_name) not in allowed:
                    name_text = _text(raw, call_name) if call_name is not None else ""
                    if name_text in {"clear", "remove", "removeAll", "removeIf",
                                     "retainAll", "replaceAll"}:
                        raise ValueError("SOURCE_STORAGE_DESTRUCTIVE_WRITE_UNPROVEN: " + field)
                    raise ValueError("SOURCE_STORAGE_MUTABLE_SLOT_ESCAPE: " + field)
                if plan["kind"] in _NESTED and _text(raw, call_name) == "computeIfAbsent":
                    outer = parent.parent
                    outer_name = outer.child_by_field_name("name") if outer is not None else None
                    if (outer is None or outer.type != "method_invocation"
                            or outer.child_by_field_name("object") != parent
                            or outer_name is None or _text(raw, outer_name) != "add"):
                        # A nested collection returned from computeIfAbsent
                        # must not escape into arbitrary mutable aliases.
                        # Standalone allocation is not a populated output.
                        if outer is not None and outer.type == "expression_statement":
                            raise ValueError("SOURCE_STORAGE_OUTPUT_NOT_WRITTEN: " + field)
                        raise ValueError("SOURCE_STORAGE_MUTABLE_SLOT_ESCAPE: " + field)
        if node.type == "method_invocation":
            receiver = node.child_by_field_name("object")
            name = node.child_by_field_name("name")
            # Clearing/removing from an allocated slot after a write must not
            # be certified as a populated source. Native destructive update
            # semantics need their own explicit state-transition contract.
            if receiver is not None and name is not None:
                receiver_text = _without_space(_text(raw, receiver))
                if (receiver_text in {field, owner + "." + field}
                        or receiver_text.startswith((field + ".", owner + "." + field + "."))):
                    if _text(raw, name) in {"clear", "remove", "removeAll", "removeIf",
                                            "retainAll", "replaceAll"}:
                        raise ValueError("SOURCE_STORAGE_DESTRUCTIVE_WRITE_UNPROVEN: " + field)
        nodes.extend(node.named_children)

    # Traverse reachable statement paths, not arbitrary descendants.
    # A live collection may legitimately be empty; this proves a reachable
    # population operation, not that the input has entries at runtime.
    def reachable_calls(node):
        if node is None:
            return [], True
        kind = node.type
        if kind in {"return_statement", "throw_statement", "break_statement", "continue_statement"}:
            return [], False
        if kind == "block":
            calls = []
            for statement in node.named_children:
                found, live = reachable_calls(statement)
                calls.extend(found)
                if not live:
                    return calls, False
            return calls, True
        if kind == "if_statement":
            condition = node.child_by_field_name("condition")
            truth = _constant_java_truth(raw, condition)
            # Unknown predicates retain both possible paths.
            if truth is True:
                return reachable_calls(node.child_by_field_name("consequence"))
            if truth is False:
                return reachable_calls(node.child_by_field_name("alternative"))
            yes, yes_live = reachable_calls(node.child_by_field_name("consequence"))
            no, no_live = reachable_calls(node.child_by_field_name("alternative"))
            return yes + no, yes_live or no_live
        if kind == "enhanced_for_statement":
            value = node.child_by_field_name("value")
            if value is None or empty_collection(value):
                return [], True
            calls, _ = reachable_calls(node.child_by_field_name("body"))
            return calls, True
        if kind in {"for_statement", "while_statement", "do_statement"}:
            condition = node.child_by_field_name("condition")
            truth = _constant_java_truth(raw, condition)
            if kind != "do_statement" and truth is False:
                return [], True
            calls, live = reachable_calls(node.child_by_field_name("body"))
            # Do not claim a later write reachable after a statically
            # infinite loop; the separate compiler still checks Java flow.
            if truth is True or (kind == "for_statement" and condition is None):
                return calls, False
            return calls, live if kind == "do_statement" else True
        if kind == "expression_statement":
            return [child for child in node.named_children if child.type == "method_invocation"], True
        return [], True

    if tree.has_error:
        raise ValueError("SOURCE_STORAGE_BODY_SYNTAX_INVALID")
    calls, _ = reachable_calls(root)
    for call in calls:
        # The same exact owner, arity and escape checks apply in loops.
        if call.type != "method_invocation":
            continue
        receiver = call.child_by_field_name("object")
        name = call.child_by_field_name("name")
        arguments = call.child_by_field_name("arguments")
        if (plan["kind"] in _NESTED and receiver is not None
                and receiver.type == "method_invocation" and name is not None
                and _text(raw, name) == "add" and arguments is not None
                and len(arguments.named_children) == 1):
            base = receiver.child_by_field_name("object")
            called = receiver.child_by_field_name("name")
            args = receiver.child_by_field_name("arguments")
            if (base is not None and _text(raw, base) in {field, owner + "." + field}
                    and called is not None and _text(raw, called) == "computeIfAbsent"
                    and args is not None and len(args.named_children) == 2):
                factory = args.named_children[1]
                implementation = _STORAGE[_NESTED[plan["kind"]]][1]
                if (factory.type == "lambda_expression"
                        and re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*->new"
                                         + re.escape(implementation) + r"<>\(\)",
                                         _without_space(_text(raw, factory)))):
                    return
        if (receiver is not None and name is not None and arguments is not None
                and _text(raw, receiver) in {field, owner + "." + field}
                and len(arguments.named_children) in methods.get(_text(raw, name), ())):
            called = _text(raw, name)
            if called in {"addAll", "putAll"} and empty_collection(arguments.named_children[-1]):
                continue
            return
    raise ValueError("SOURCE_STORAGE_OUTPUT_NOT_WRITTEN: " + field)


def _verify_scalar_write(body, plan, owner):
    """Prove exactly one direct assignment to an immutable owned scalar.

    Never accept a local variable, another producer's field, a self-read,
    an update in a lambda/conditional, a compound assignment or a null
    literal. The host reader fails if the value is absent at runtime.
    """
    from .java_region_parser import _parse, _text
    field = plan["field"]
    raw, tree = _parse("class MmmScalar { void f() {\n" + body + "\n} }")
    root = tree.named_children[0].child_by_field_name("body").named_children[0].child_by_field_name("body")
    writes = []
    for statement in root.named_children:
        if statement.type in {"return_statement", "throw_statement"}:
            break
        if statement.type != "expression_statement" or not statement.named_children:
            continue
        expr = statement.named_children[0]
        if expr.type != "assignment_expression":
            continue
        left = expr.child_by_field_name("left")
        right = expr.child_by_field_name("right")
        operator = expr.child_by_field_name("operator")
        if (left is not None and _without_space(_text(raw, left)) in {field, owner + "." + field}
                and right is not None and right.type != "null_literal"
                and operator is not None and _text(raw, operator) == "="):
            writes.append(left)
    if len(writes) != 1:
        raise ValueError("SOURCE_STORAGE_OUTPUT_NOT_WRITTEN: " + field)
    # All occurrences of the reserved slot must be the single admitted LHS.
    # This rejects a shadowed local, a branch-only secondary write, and
    # reading the previous (possibly uninitialized) value as new production.
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type == "identifier" and _text(raw, node) == field:
            if node != writes[0] and node.parent != writes[0]:
                raise ValueError("SOURCE_STORAGE_SCALAR_FOREIGN_ACCESS: " + field)
        stack.extend(node.named_children)


def _without_space(text):
    return "".join(text.split())


def verify_materialized_storage(raw, nested, atom, producer_node):
    """Reconstruct the typed output ABI from actual Java after compile/repair.

    This is intentionally source proof, not runtime evidence. No field or
    getter may substitute for the source operation that populates it.
    """
    from .java_region_parser import _text, _name
    field, reader = storage_identity(atom)
    # Keep the real Java class node distinct from storage-type regex matches.
    if nested is None or nested.type != "class_declaration":
        raise ValueError("SOURCE_STORAGE_OWNER_INVALID")
    owner = _name(nested, raw)
    body = nested.child_by_field_name("body")
    if not _IDENTIFIER.fullmatch(owner) or body is None:
        raise ValueError("SOURCE_STORAGE_OWNER_INVALID")
    fields, readers = [], []
    for member in body.named_children:
        if member.type == "field_declaration":
            for child in member.named_children:
                if child.type == "variable_declarator" and _name(child, raw) == field:
                    fields.append((member, child))
        elif member.type == "method_declaration" and _name(member, raw) == reader:
            readers.append(member)
    if not fields and not readers:
        return None
    if len(fields) != 1 or len(readers) != 1:
        raise ValueError("SOURCE_STORAGE_OUTPUT_ABI_MISSING: " + field)
    declared, variable = fields[0]
    getter = readers[0]
    declared_type = _text(raw, declared.child_by_field_name("type"))
    normalized = _without_space(declared_type)
    match = re.fullmatch(r"(java\.util\.(?:List|Set|Map))<([^<>]+)>", normalized)
    nested_type_match = re.fullmatch(r"java\.util\.Map<([^<>,]+),java\.util\.(List|Set)<([^<>,]+)>>", normalized)
    if nested_type_match is not None:
        mode = "map_" + nested_type_match[2].lower()
        kinds = (nested_type_match[1], nested_type_match[3])
    elif match is not None:
        mode = {value[0]: key for key, value in _STORAGE.items()}[match[1]]
        kinds = tuple(match[2].split(","))
    elif normalized in _VALUE_TYPES:
        mode, kinds = "scalar", (normalized,)
    else:
        raise ValueError("SOURCE_STORAGE_OUTPUT_TYPE_INVALID: " + field)
    plan = compile_storage(atom, mode, kinds, tuple(range(len(kinds))))
    modifiers = next((c for c in declared.named_children if c.type == "modifiers"), None)
    flags = set(_text(raw, modifiers).split()) if modifiers is not None else set()
    value = variable.child_by_field_name("value")
    required_flags = {"private", "static"} if mode == "scalar" else {"private", "static", "final"}
    if (not required_flags <= flags or (mode == "scalar" and "final" in flags) or value is None
            or _without_space(_text(raw, value)) != _without_space(plan["initializer"])):
        raise ValueError("SOURCE_STORAGE_OUTPUT_INITIALIZER_DRIFT: " + field)
    getter_flags = next((c for c in getter.named_children if c.type == "modifiers"), None)
    parameters = getter.child_by_field_name("parameters")
    return_type = getter.child_by_field_name("type")
    getter_body = getter.child_by_field_name("body")
    if (getter_flags is None or not {"public", "static"} <= set(_text(raw, getter_flags).split())
            or parameters is None or parameters.named_children or return_type is None
            or _without_space(_text(raw, return_type)) != normalized
            or getter_body is None
            or _without_space(_text(raw, getter_body))
               != _without_space("{ return " + reader_expression(plan) + "; }")):
        raise ValueError("SOURCE_STORAGE_OUTPUT_READER_DRIFT: " + field)
    if (producer_node is None or producer_node.type != "method_declaration"
            or producer_node.parent != body
            or _name(producer_node, raw) != atom["method"]):
        raise ValueError("SOURCE_STORAGE_PRODUCER_OWNER_MISMATCH: " + field)
    producer_body = producer_node.child_by_field_name("body")
    if producer_body is None:
        raise ValueError("SOURCE_STORAGE_PRODUCER_BODY_MISSING: " + field)
    verify_storage_write(_text(raw, producer_body)[1:-1], plan, owner)
    return plan


def _consumes_source_output(raw, body, *, owner, plan, consumer_owner,
                            reader_arities=(0,), reader_owners=None,
                            require_transfer_value=False, consumer_storage=None):
    """Conservative receiver-specific dataflow into reachable effects or exact owned outputs.

    A similarly named call elsewhere in a dead branch cannot certify a read
    by a different receiver. Only exact getter/field identities and aliases
    that carry those values into actual effect arguments or guards count.
    """
    from .java_region_parser import _text
    from .host_callback_body import _effect_operation
    reader = plan["reader"]
    # Canonical runtime source expressions are compared by Java AST tokens,
    # not a whitespace-stripped substring or a guessed method name.
    expected_expression = None
    if plan.get("source_expression"):
        from .java_region_parser import _parse
        expression_raw, expression_root = _parse("class MmmSourceExpr { Object f() { return "
                                                  + plan["source_expression"] + "; } }")
        expression_method = expression_root.named_children[0].child_by_field_name("body").named_children[0]
        expression_node = expression_method.child_by_field_name("body").named_children[0].named_children[0]
        def tokens(data, node):
            if node.type in {"line_comment", "block_comment"}:
                return ()
            if node.children:
                return tuple(item for child in node.children for item in tokens(data, child))
            return ((node.type, _text(data, node)),)
        expected_expression = tokens(expression_raw, expression_node)

    def constant_truth(node):
        return _constant_java_truth(raw, node)

    def depends(node, aliases):
        if node is None or node.type in {"lambda_expression", "class_body",
                                        "method_declaration", "class_declaration"}:
            return False
        if expected_expression is not None and tokens(raw, node) == expected_expression:
            return True
        if node.type == "identifier":
            return aliases.get(_text(raw, node), (False, False))[0]
        if node.type == "ternary_expression":
            condition = node.child_by_field_name("condition")
            yes = node.child_by_field_name("consequence")
            no = node.child_by_field_name("alternative")
            known = constant_truth(condition)
            if known is not None:
                return depends(yes if known else no, aliases)
            # A producer mentioned only in one optional arm is not a
            # definite value at the consumer; a conditional with identical
            # arms does not carry its condition into the resulting value.
            if yes is not None and no is not None:
                return (depends(yes, aliases) and depends(no, aliases)) or (
                    _text(raw, yes) != _text(raw, no) and depends(condition, aliases))
            return False
        if node.type == "binary_expression":
            operator = node.child_by_field_name("operator")
            if operator is not None and _text(raw, operator) in {"&&", "||"}:
                if constant_truth(node) is not None:
                    return False
        if node.type == "method_invocation":
            name = node.child_by_field_name("name")
            receiver = node.child_by_field_name("object")
            args = node.child_by_field_name("arguments")
            if (name is not None and _text(raw, name) == reader
                    and args is not None and len(args.named_children) in reader_arities
                    and ((receiver is not None and _text(raw, receiver) in (reader_owners or {owner}))
                         or (receiver is None and consumer_owner == owner))
                    and (receiver is None or _text(raw, receiver) not in aliases)):
                return True
        # Method/field identifiers are names, not variable uses.
        ignored = []
        if node.type == "method_invocation":
            ignored = [node.child_by_field_name("name")]
        elif node.type == "field_access":
            ignored = [node.child_by_field_name("field")]
        return any(depends(child, aliases) for child in node.named_children
                   if child not in ignored)

    def external_receiver(node, aliases):
        from .java_effect_receivers import receiver_base
        base = receiver_base(node)
        if (base is None or base.type in {"object_creation_expression",
                "array_creation_expression", "lambda_expression", "method_invocation"}
                or _text(raw, base) == "this" or depends(node, aliases)):
            return False
        identity = _text(raw, base)
        if identity in aliases:
            return aliases[identity][1]
        return base.type in {"identifier", "field_access"}

    def external_origin(node, aliases):
        if node is None or depends(node, aliases):
            return False
        # Preserve definite receiver identities across local aliases.
        # A method result may be a fresh container, so do not infer that
        # it owns an external effect just from the method's name.
        if node.type in {"identifier", "field_access", "array_access"}:
            return external_receiver(node, aliases)
        if node.type in {"parenthesized_expression", "cast_expression"}:
            value = (node.child_by_field_name("value")
                     if node.type == "cast_expression" else
                     node.named_children[0] if len(node.named_children) == 1 else None)
            return external_origin(value, aliases)
        return False

    def alias_value(node, aliases):
        return depends(node, aliases), external_origin(node, aliases)

    def join_alias(values):
        return (bool(values) and all(value[0] for value in values),
                bool(values) and all(value[1] for value in values))

    def visit(node, aliases, guard=False):
        if node is None:
            return False, True
        kind = node.type
        if kind in {"block", "else_clause"}:
            before = set(aliases)
            for statement in node.named_children:
                found, live = visit(statement, aliases, guard)
                if found or not live:
                    return found, live
            for name in set(aliases) - before:
                del aliases[name]
            return False, True
        if kind in {"return_statement", "throw_statement", "break_statement", "continue_statement"}:
            return False, False
        if kind == "local_variable_declaration":
            for variable in node.named_children:
                if variable.type == "variable_declarator":
                    name = variable.child_by_field_name("name")
                    if name is not None:
                        value = alias_value(variable.child_by_field_name("value"), aliases)
                        aliases[_text(raw, name)] = value
            return False, True
        if kind == "if_statement":
            condition = node.child_by_field_name("condition")
            truth = constant_truth(condition)
            controlled = guard or depends(condition, aliases)
            yes_aliases, no_aliases = dict(aliases), dict(aliases)
            yes = (False, False) if truth is False else visit(
                node.child_by_field_name("consequence"), yes_aliases, controlled)
            no = (False, False) if truth is True else visit(
                node.child_by_field_name("alternative"), no_aliases, controlled)
            live = [state for outcome, state in ((yes, yes_aliases), (no, no_aliases))
                    if outcome[1]]
            # Preserve a taint only when every live branch retains it.
            for name in aliases:
                aliases[name] = join_alias([state.get(name, (False, False)) for state in live])
            return yes[0] or no[0], bool(live)
        if kind in {"for_statement", "while_statement", "do_statement"}:
            # Analyse a reachable iteration, not merely an enhanced-for.
            # A standard indexed traversal of the produced collection must
            # be able to carry its values into a real consumer as well.
            inner = dict(aliases)
            if kind == "for_statement":
                for index, child in enumerate(node.children):
                    if node.field_name_for_child(index) != "init":
                        continue
                    if child.type == "local_variable_declaration":
                        _, live = visit(child, inner, guard)
                        if not live:
                            return False, True
                    elif child.type == "assignment_expression":
                        left, right = (child.child_by_field_name(key) for key in ("left", "right"))
                        if left is not None and left.type == "identifier" and _text(raw, left) in inner:
                            inner[_text(raw, left)] = alias_value(right, inner)
            condition = node.child_by_field_name("condition")
            truth = constant_truth(condition)
            if kind != "do_statement" and truth is False:
                for key in aliases:
                    aliases[key] = inner.get(key, (False, False))
                return False, True
            initial = dict(inner)
            # A do-while's condition cannot guard the first body execution.
            controlled = guard or (kind != "do_statement" and depends(condition, inner))
            found, _ = visit(node.child_by_field_name("body"), inner, controlled)
            # The body may execute zero times, or exit early. Only keep
            # definite dataflow already present on entry and after an
            # iteration. Updates may change a local's origin afterwards.
            for key in aliases:
                aliases[key] = join_alias([initial.get(key, (False, False)),
                                           inner.get(key, (False, False))])
            if kind == "for_statement":
                for index, child in enumerate(node.children):
                    if node.field_name_for_child(index) != "update":
                        continue
                    if child.type == "assignment_expression":
                        target = child.child_by_field_name("left")
                        if target is not None and target.type == "identifier" and _text(raw, target) in aliases:
                            aliases[_text(raw, target)] = (False, False)
            return found, True
        if kind == "enhanced_for_statement":
            value = node.child_by_field_name("value")
            name = node.child_by_field_name("name")
            if value is None or name is None:
                return False, True
            inner = dict(aliases)
            inner[_text(raw, name)] = (depends(value, aliases), False)
            found, _ = visit(node.child_by_field_name("body"), inner, guard)
            # The loop can execute zero times. No alias modified by the loop
            # becomes a definite source dependency after it.
            for key in aliases:
                aliases[key] = join_alias([aliases[key], inner.get(key, (False, False))])
            return found, True
        if kind != "expression_statement" or not node.named_children:
            # Unknown control-flow is not a proof; invalidate local aliases.
            if kind not in {"line_comment", "block_comment"}:
                aliases.update((name, (False, False)) for name in aliases)
            return False, True
        expression = node.named_children[0]
        if expression.type == "assignment_expression":
            left = expression.child_by_field_name("left")
            right = expression.child_by_field_name("right")
            if consumer_storage is not None:
                field = consumer_storage["field"]
                if (consumer_storage["kind"] == "scalar" and left is not None
                        and _without_space(_text(raw, left)) in {field, consumer_owner + "." + field}):
                    return depends(right, aliases), True
                if left is None or left.type != "identifier" or _text(raw, left) not in aliases:
                    return False, True
            if left is not None and left.type == "identifier":
                name = _text(raw, left)
                if name in aliases:
                    aliases[name] = alias_value(right, aliases)
                    return False, True
            if left is not None and left.type in {"field_access", "array_access"}:
                receiver = left.child_by_field_name("object" if left.type == "field_access" else "array")
                if receiver is not None and external_receiver(receiver, aliases):
                    return ((not require_transfer_value and guard) or depends(right, aliases)) and _effect_operation(
                        "assign", _text(raw, node)), True
        if expression.type == "method_invocation":
            receiver = expression.child_by_field_name("object")
            name = expression.child_by_field_name("name")
            args = expression.child_by_field_name("arguments")
            if consumer_storage is not None:
                if receiver is None or name is None or args is None:
                    return False, True
                field = consumer_storage["field"]
                targets = {field, consumer_owner + "." + field}
                kind = consumer_storage["kind"]
                method = _text(raw, name)
                allowed = {"list": {"add", "addAll"}, "set": {"add", "addAll"},
                           "map": {"put", "putAll", "putIfAbsent"},
                           "map_list": {"put", "putAll", "putIfAbsent"},
                           "map_set": {"put", "putAll", "putIfAbsent"}}.get(kind, set())
                if _without_space(_text(raw, receiver)) in targets and method in allowed:
                    return depends(args, aliases), True
                if kind in _NESTED and method == "add" and receiver.type == "method_invocation":
                    nested_owner = receiver.child_by_field_name("object")
                    nested_name = receiver.child_by_field_name("name")
                    if (nested_owner is not None and nested_name is not None
                            and _without_space(_text(raw, nested_owner)) in targets
                            and _text(raw, nested_name) == "computeIfAbsent"):
                        return depends(receiver, aliases) or depends(args, aliases), True
                return False, True
            if (receiver is not None and name is not None and args is not None
                    and external_receiver(receiver, aliases)
                    and ((require_transfer_value and not _text(raw, name).startswith(
                            ("register", "bind", "attach", "install")))
                         or (not require_transfer_value and _text(raw, name).startswith(
                            ("register", "bind", "attach", "add", "put", "set", "write",
                             "store", "persist", "publish", "draw", "install"))))
                    and _effect_operation("call", _text(raw, node))):
                return (not require_transfer_value and guard) or depends(args, aliases), True
        return False, True

    return visit(body, {})[0]


def storage_consumer_matches(output, consumer):
    # Old receipts have only the requirement identity. New explicit
    # cross-feature routes carry the original directed worksheet records.
    if output.get("source_record") and consumer.get("source_record"):
        return source_record_can_supply(output["source_record"], consumer["source_record"])
    return consumer.get("requirement_id") == output.get("requirement_id")


def verify_storage_access_graph(raw, root, storage_outputs, source_consumers):
    """Independently enforce single-writer storage and initialization ordering.

    Java private nested fields are accessible to sibling nested types, so
    javac alone cannot protect producer ownership. Inspect the complete AST,
    not only the method which happened to satisfy the connected-read check.
    """
    from .java_region_parser import _name, _text

    def ancestor_member(node):
        current = node
        while current is not None:
            if current.type in {"method_declaration", "field_declaration",
                                "constructor_declaration", "static_initializer"}:
                return current
            current = current.parent
        return None

    def owner_of(member):
        current = member.parent if member is not None else None
        while current is not None:
            if current.type == "class_declaration":
                return _name(current, raw)
            current = current.parent
        return None

    fields = {output["plan"]["field"]: output for output in storage_outputs}
    readers = {output["plan"]["reader"]: output for output in storage_outputs}
    if len(fields) != len(storage_outputs) or len(readers) != len(storage_outputs):
        raise ValueError("SOURCE_STORAGE_OUTPUT_ID_COLLISION")
    execution = {(_name(row["method"], raw), row["owner"]): row
                 for row in source_consumers}
    pending = [root]
    while pending:
        node = pending.pop()
        if node.type == "identifier":
            name = _text(raw, node)
            if name.startswith(_FIELD_PREFIX):
                output = fields.get(name)
                member = ancestor_member(node)
                if output is None or member is None or owner_of(member) != output["owner"]:
                    raise ValueError("SOURCE_STORAGE_FOREIGN_FIELD_ACCESS: " + name)
                plan = output["plan"]
                if member.type == "field_declaration":
                    # Only the declaration of this exact field may mention it.
                    if node.parent.type != "variable_declarator" or node.parent.child_by_field_name("name") != node:
                        raise ValueError("SOURCE_STORAGE_FOREIGN_FIELD_ACCESS: " + name)
                elif (member.type != "method_declaration"
                      or _name(member, raw) not in {plan["method"], plan["reader"]}):
                    raise ValueError("SOURCE_STORAGE_FOREIGN_FIELD_ACCESS: " + name)
        if node.type == "method_invocation":
            name_node = node.child_by_field_name("name")
            name = _text(raw, name_node) if name_node is not None else ""
            if name in readers:
                output = readers[name]
                member = ancestor_member(node)
                receiver = node.child_by_field_name("object")
                actual_owner = owner_of(member)
                if (receiver is not None and _text(raw, receiver) != output["owner"]) or (
                        receiver is None and actual_owner != output["owner"]):
                    raise ValueError("SOURCE_STORAGE_READER_OWNER_MISMATCH: " + name)
                if member is not None and member.type == "method_declaration":
                    consumer = execution.get((_name(member, raw), actual_owner))
                    if consumer is not None and consumer["index"] <= output["index"]:
                        raise ValueError("SOURCE_STORAGE_READ_BEFORE_PRODUCTION: " + name)
                    target = output.get("consumer_atomic_ref")
                    if target is not None and (consumer is None or consumer.get("atomic_ref") != target
                            or not storage_consumer_matches(output, consumer)):
                        raise ValueError("SOURCE_STORAGE_READER_CONSUMER_MISMATCH: " + name)
                else:
                    raise ValueError("SOURCE_STORAGE_READ_BEFORE_PRODUCTION: " + name)
        pending.extend(node.named_children)


def verify_required_source_reads(body, frame):
    """Validate the required dataflow while authoring the real consumer."""
    required = frame.get("host_required_source_readers", ())
    if not required:
        return
    from .java_region_parser import _parse
    raw, root = _parse("class SourceConsumer { void run() {\n" + body + "\n} }")
    owner = root.named_children[0]
    method = owner.child_by_field_name("body").named_children[0]
    for reader in required:
        if not _consumes_source_output(
                raw, method.child_by_field_name("body"), owner=reader["owner"],
                plan={"reader": reader["name"], "field": reader["field"]},
                consumer_owner=frame["host_source_producer_owner"],
                consumer_storage=frame.get("host_source_storage")):
            raise ValueError("SOURCE_STORAGE_CONSUMER_UNCONNECTED: " + reader["atomic_ref"])


def verify_connected_storage_consumers(raw, root, storage_outputs, source_consumers):
    """Require an exact, reachable, lifecycle-ordered use of each storage read."""
    for output in storage_outputs:
        owner, plan, index = output["owner"], output["plan"], output["index"]
        if not any(
            consumer["index"] > index
            and storage_consumer_matches(output, consumer)
            and (not output.get("consumer_atomic_ref")
                 or consumer.get("atomic_ref") == output["consumer_atomic_ref"])
            and _consumes_source_output(
                raw, consumer["method"].child_by_field_name("body"),
                owner=owner, plan=plan, consumer_owner=consumer["owner"],
                require_transfer_value=bool(consumer.get("deferred_transfer")),
                consumer_storage=consumer.get("storage_plan"))
            for consumer in source_consumers
        ):
            from .generation_source_recovery import SourceDependencyFailure
            raise SourceDependencyFailure(
                "SOURCE_STORAGE_CONSUMER_UNCONNECTED", atomic_ref=plan["atomic_ref"],
                consumer_atomic_ref=output.get("consumer_atomic_ref"),
                detail="Expected lifecycle-ordered consumer "
                + str(output.get("consumer_atomic_ref") or "(same requirement)")
                + " to carry " + owner + "." + plan["reader"]
                + "() into an external effect.")
    verify_storage_access_graph(raw, root, storage_outputs, source_consumers)
