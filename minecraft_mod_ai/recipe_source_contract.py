"""Source-owned transfer topology before concrete registry-port allocation.

A collection's independent source entries, not a proposed material graph,
set the row frontier. Binding cannot change multiplicity, add/delete rows,
or replace a result with a service/record identifier. Rejected contracts
never publish item declarations; only complete admitted receipts replay.
"""
from __future__ import annotations

import json
import re
from copy import deepcopy

from jsonschema import Draft202012Validator, ValidationError

from .conversion_dependencies import material_frontier
from .host_port_schema import material_item_ref as _item_ref, closed_object as _record
from .source_operation_graph import digest
from .spec_identity import canonical_spec_id
from .token_budgeted_text import token_budgeted_array, token_budgeted_text

VERSION = "recipe-source-contract-v2"


class TransferContractRejected(ValueError):
    pass


def _source_texts(source):
    texts = {}

    def visit(value, path):
        if isinstance(value, str) and value.strip():
            texts[path] = value
        elif isinstance(value, dict):
            for key, child in value.items():
                if key != "source_requirement_id":
                    visit(child, path + "." + key)
        elif isinstance(value, list):
            for index, child in enumerate(value):
                visit(child, path + "[" + str(index) + "]")

    for path, record in _owned_transfer_source_records(source):
        visit(record, path)
    return texts


def _owned_transfer_source_records(source):
    owner = source["exact_source_record"].get("source_requirement_id")
    if not isinstance(owner, str) or not owner.strip():
        raise TransferContractRejected("SOURCE_TRANSFER_REQUIREMENT_OWNER_REQUIRED")
    yield "resource", source["exact_source_record"]
    yield "requirement", source["original_requirement"]
    for index, row in enumerate(source.get("source_registry_definitions", ())):
        if isinstance(row, dict) and row.get("source_requirement_id") == owner:
            yield "registry[" + str(index) + "]", row
    for index, record in _owned_execution_records(source, owner):
        yield "execution[" + str(index) + "].record", record


def _owned_execution_records(source, owner):
    """Only original, same-owner worksheet records are source witnesses."""
    for index, behavior in enumerate(source.get("source_execution_behaviors", ())):
        if not isinstance(behavior, dict) or behavior.get("requirement_id") != owner:
            continue
        record = behavior.get("record")
        if isinstance(record, dict) and record.get("source_requirement_id") == owner:
            yield index, record


def _unit_schema(texts):
    text = token_budgeted_text()
    unit = _record({"source_ref": {"type": "string", "enum": sorted(texts)},
                    "clause": text, "result_quote": text,
                    "input_occurrences": token_budgeted_array(text, min_items=1)})
    return _record({"units": token_budgeted_array(unit, min_items=1)})


def _exact_interval(text, quote):
    start = text.find(quote)
    if not quote.strip() or start < 0 or text.find(quote, start + 1) >= 0:
        raise TransferContractRejected("SOURCE_TRANSFER_WITNESS_NOT_UNIQUE")
    return start, start + len(quote)


def _validate_units(texts, units):
    occupied = {}
    for unit in units:
        ref, clause = unit["source_ref"], unit["clause"]
        start, end = _exact_interval(texts[ref], clause)
        spans = occupied.setdefault(ref, [])
        if any(start < b and a < end for a, b in spans):
            raise TransferContractRejected("SOURCE_TRANSFER_WITNESS_OVERLAP")
        spans.append((start, end))
        for quote in [unit["result_quote"], *unit["input_occurrences"]]:
            if not quote.strip() or quote not in clause:
                raise TransferContractRejected("SOURCE_TRANSFER_PORT_WITNESS_DRIFT")


def _known_port(quote, source):
    # Exact vanilla IDs and exact spelling of a declared same-owner item are
    # stable identities. Do not derive a registry ID from a semantic category.
    if re.fullmatch(r"minecraft:[a-z0-9_./-]+", quote):
        return quote
    owner = source["exact_source_record"].get("source_requirement_id")
    if owner and re.fullmatch(r"[A-Za-z][A-Za-z0-9 _-]+", quote):
        name = canonical_spec_id(quote)
        if any(row["id"] == name and owner in row.get("requirement_refs", ())
               for row in source["materialized_item_targets"]):
            return name
    return None


def _port_schema(quote, source, generic):
    known = _known_port(quote, source)
    return {"const": known} if known is not None else generic


def _inputs(unit):
    return {"i" + str(i): quote for i, quote in enumerate(dict.fromkeys(unit["input_occurrences"]))}


def _binding_schema(source, units, runtime_only):
    generic = _item_ref(source)
    fields = {}
    for index, unit in enumerate(units):
        fields["u" + str(index)] = _record({
            "execution_owner": ({"const": "runtime_action"} if runtime_only else
                                {"type": "string", "enum": ["runtime_action", "vanilla_recipe"]}),
            "kind": {"type": "string", "enum": ["crafting_recipe", "smelting_recipe"]},
            "inputs": _record({key: _port_schema(quote, source, generic)
                               for key, quote in _inputs(unit).items()}),
            "result": _port_schema(unit["result_quote"], source, generic),
            "runtime_details": token_budgeted_text({"type": "string"}),
        })
    return _record(fields)


def _port_id(port, occupied):
    if isinstance(port, str):
        return port
    name = port["new_item_id"]
    if name in occupied or not port["role"].strip():
        raise TransferContractRejected("SOURCE_TRANSFER_NEW_ITEM_ID_CONFLICT: " + name)
    return name


def _project_unit(unit, binding, occupied):
    # Host expansion owns count: identical source occurrences share one port.
    by_quote = {quote: binding["inputs"][key] for key, quote in _inputs(unit).items()}
    inputs = [deepcopy(by_quote[quote]) for quote in unit["input_occurrences"]]
    output = deepcopy(binding["result"])
    owner, kind, details = binding["execution_owner"], binding["kind"], binding["runtime_details"]
    if owner == "vanilla_recipe" and (details or len(inputs) > (1 if kind == "smelting_recipe" else 9)):
        raise TransferContractRejected("SOURCE_TRANSFER_NATIVE_FORMAT_INVALID")
    row = {"execution_owner": owner, "kind": kind, "ingredients": inputs,
           "result": output, "runtime_details": details}
    resolved = (owner, kind, [_port_id(port, occupied) for port in inputs],
                _port_id(output, occupied), details)
    return row, resolved


def _validate_new_item_declarations(rows):
    declarations = {}
    for row in rows:
        for port in [*row["ingredients"], row["result"]]:
            if isinstance(port, str):
                continue
            name, role = port["new_item_id"], port["role"].strip()
            if declarations.setdefault(name, role) != role:
                raise TransferContractRejected("SOURCE_TRANSFER_NEW_ITEM_DECLARATION_DRIFT: " + name)


def _project_rows(units, bindings, occupied):
    pairs = [_project_unit(unit, bindings["u" + str(index)], occupied)
             for index, unit in enumerate(units)]
    rows, resolved = [p[0] for p in pairs], [p[1] for p in pairs]
    _validate_new_item_declarations(rows)
    signatures = {digest([owner, kind, sorted(inputs) if owner == "vanilla_recipe" or not details else inputs,
                          output, details.strip()])
                  for owner, kind, inputs, output, details in resolved}
    if len(signatures) != len(units):
        raise TransferContractRejected("SOURCE_TRANSFER_DUPLICATE_CONVERSION")
    available, blocked = material_frontier(resolved)
    if any(resolved[index][3] not in available for index in blocked):
        raise TransferContractRejected("SOURCE_TRANSFER_BASE_MATERIAL_UNRESOLVED")
    return rows


def _review_schema(units):
    return _record({"coverage": {"type": "string", "enum": ["complete", "incomplete"]},
                    **{"u" + str(i): {"type": "string", "enum": ["exact", "conflated",
                        "wrong_mapping", "wrong_quantity", "wrong_owner", "missing_metadata"]}
                       for i in range(len(units))}})


def _require_review(review):
    rejected = [key + "=" + value for key, value in review.items()
                if value != ("complete" if key == "coverage" else "exact")]
    if rejected:
        raise TransferContractRejected("SOURCE_TRANSFER_REVIEW_REJECTED: " + ", ".join(rejected))


def _infer(generate, router, schema, context, instruction, description):
    answer = generate(router, "planner", (
        {"role": "system", "content": instruction},
        {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
    ), response_schema=schema, enable_tools=False, description=description)
    try:
        Draft202012Validator(schema).validate(answer)
    except ValidationError as error:
        raise TransferContractRejected("SOURCE_TRANSFER_SCHEMA_REJECTED: " + error.message) from error
    return answer


def _author_contract(generate, router, source, texts, runtime_only, occupied, rejection):
    units = _infer(generate, router, _unit_schema(texts), {
        "source": source, "source_texts": texts,
        "prior_rejection": rejection,
    }, "Partition the exact resource into its complete set of independent physical inventory "
       "conversions before selecting any registry item. Each unit is one executable mapping "
       "to one physical result, not the registry/service that resolves it. Preserve separate "
       "alternatives and every source-defined quantity as repeated input occurrences. Copy "
       "a unique minimal exact clause from one source_ref, and copy its exact result and "
       "consumed material phrases from that clause. Do not count summary descriptions twice, "
       "merge separate alternatives, include nonconsumed context, or invent a source quote. "
       "Registry definitions, the original requirement, and exact same-owner execution "
       "records may supply missing source detail. Context does not independently grant "
       "this resource authority over a different action. Do not invent absent material facts.",
       "Partition source-owned transfer units")["units"]
    _validate_units(texts, units)
    bindings = _infer(generate, router, _binding_schema(source, units, runtime_only), {
        "source": source, "units": {"u" + str(i): {**u, "input_ports": _inputs(u)}
                                      for i, u in enumerate(units)},
        "prior_rejection": rejection,
    }, "Bind every fixed unit to actual physical inventory items. Select existing IDs for "
       "the same item, or declare a genuinely absent item at its exact port. A result is not "
       "a service, recipe key or registry. A harvested input is not its finished output. "
       "The host owns row count and multiplicity; do not introduce additional conversions. "
       "Preserve each unit's conditions, metadata and execution authority in runtime_details; "
       "only independently executable ordinary native recipes may use vanilla_recipe with empty details.",
       "Bind fixed source transfer ports")
    rows = _project_rows(units, bindings, occupied)
    review = _infer(generate, router, _review_schema(units), {"source": source, "units": units, "rows": rows},
        "Independently verify all source-defined conversions, including missing alternatives. "
        "Check that each unit is exactly one real inventory conversion and each bound input, "
        "multiplicity, output, execution owner and runtime metadata matches its exact source. "
        "A proposed row or registered item is not its own evidence. Reject conflated alternatives, "
        "wrong physical roles, incomplete source coverage and lost conditions. Use complete and "
        "exact only for an entirely faithful collection.", "Admit source-bound material collection")
    _require_review(review)
    return {"units": units, "bindings": bindings, "review": review}


def _replay(source, texts, runtime_only, occupied, receipt):
    if not isinstance(receipt, dict) or set(receipt) != {"contract", "sha256"}:
        raise TransferContractRejected("SOURCE_TRANSFER_RECEIPT_INVALID")
    contract = receipt["contract"]
    if receipt["sha256"] != digest([VERSION, source, runtime_only, sorted(occupied), contract]):
        raise TransferContractRejected("SOURCE_TRANSFER_RECEIPT_DRIFT")
    units = contract["units"]
    Draft202012Validator(_unit_schema(texts)).validate({"units": units})
    _validate_units(texts, units)
    Draft202012Validator(_binding_schema(source, units, runtime_only)).validate(contract["bindings"])
    Draft202012Validator(_review_schema(units)).validate(contract["review"])
    _require_review(contract["review"])
    return _project_rows(units, contract["bindings"], occupied)


def author_source_bound_collection(router, source, entities, *, generate, runtime_only, progress=None, checkpoint=None):
    """One bounded source-level repair, with no partially published material IDs."""
    occupied = set(entities)
    texts = _source_texts(source)
    if not texts:
        raise TransferContractRejected("SOURCE_TRANSFER_WITNESS_REQUIRED")
    key = VERSION + ":" + digest([source, runtime_only, sorted(occupied)])
    saved = (progress or {}).get(key)
    if saved is not None:
        return _replay(source, texts, runtime_only, occupied, saved)
    try:
        contract = _author_contract(generate, router, source, texts, runtime_only, occupied, None)
    except TransferContractRejected as rejection:
        contract = _author_contract(generate, router, source, texts, runtime_only, occupied, str(rejection))
    receipt = {"contract": contract, "sha256": digest([VERSION, source, runtime_only, sorted(occupied), contract])}
    rows = _replay(source, texts, runtime_only, occupied, receipt)
    if checkpoint is not None:
        checkpoint(key, deepcopy(receipt))
    elif isinstance(progress, dict):
        progress[key] = deepcopy(receipt)
    return rows
