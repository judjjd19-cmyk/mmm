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

VERSION = "recipe-source-contract-v4"


class TransferContractRejected(ValueError):
    """Rejected unpublished candidate with exact owner/validator evidence."""

    def __init__(self, message, *, diagnostic=None, stage=None, rejected_candidate=None):
        super().__init__(message)
        self.diagnostic = dict(diagnostic or {})
        self.stage = stage
        self.rejected_candidate = deepcopy(rejected_candidate)

    def bind_candidate(self, stage, candidate):
        self.stage = stage
        self.rejected_candidate = deepcopy(candidate)
        return self

    def repair_evidence(self):
        return {"stage": self.stage, "rejected_candidate": self.rejected_candidate,
                "diagnostic": deepcopy(self.diagnostic)}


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


# Closed finite source-witness frontier. Bounds derive only from owned text,
# not an arbitrary number of recipes or ingredients. Quantities are compressed.
_EN_NUM = {
    word: i
    for i, word in enumerate(
        (
            "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen"
        ).split()
    )
}
_EN_TENS = {
    word: i * 10
    for i, word in enumerate(
        "zero ten twenty thirty forty fifty sixty seventy eighty ninety".split()
    )
    if i >= 2
}
_KO_NUM = {
    word: i
    for i, word in enumerate("영 한 두 세 네 다섯 여섯 일곱 여덟 아홉 열".split())
}
_KO_NUM.update({"하나": 1, "둘": 2, "셋": 3, "넷": 4})
_KO_TENS = {
    "열": 10,
    "스무": 20,
    "스물": 20,
    "서른": 30,
    "마흔": 40,
    "쉰": 50,
    "예순": 60,
    "일흔": 70,
    "여든": 80,
    "아흔": 90,
}
_KO_ONES = "|".join(
    sorted((k for k, v in _KO_NUM.items() if 1 <= v <= 9), key=len, reverse=True)
)
_KO_TENS_PATTERN = "|".join(sorted(_KO_TENS, key=len, reverse=True))
_SMALL_WORDS = "|".join(sorted((*_EN_TENS, *_EN_NUM, *_KO_NUM), key=len, reverse=True))
_TENS_WORDS = "|".join(_EN_TENS)
_DIGIT_WORDS = "|".join(w for w, n in _EN_NUM.items() if 1 <= n <= 9)
_CARDINAL = (
    r"(?:[+-]?[0-9]+(?:[.,][0-9]+)*|(?:"
    + _TENS_WORDS
    + r")(?:[- ](?:"
    + _DIGIT_WORDS
    + r"))?|(?:"
    + _KO_TENS_PATTERN
    + r")(?: ?(?:"
    + _KO_ONES
    + r"))?|"
    + _SMALL_WORDS
    + r")"
)
# Unsupported scale/aggregate words are explicit ambiguity, not implicit one.
_UNSUPPORTED_CARDINAL = r"(?:hundred|thousand|million|billion|dozen|half|quarter|double|triple|백|천|만|억|반|수십|수백)"
_EN_UNIT = r"(?:pieces?|units?|items?|copies?|servings?)"
_KO_UNIT = r"(?:개|장|병|마리|회|쌍|묶음|조각|단위)"
_MODIFIER = r"(?:some|several|many|multiple|few|each|any|at least|at most|up to|about|around|approximately|more than|less than|between|from|여러|몇|약|최소|최대|각각)"


def _cardinal(value):
    value = value.casefold().strip()
    if re.fullmatch(r"[+]?[0-9]+", value):
        return int(value)
    if re.fullmatch(r"[+]?[0-9]{1,3}(?:,[0-9]{3})+", value):
        return int(value.replace(",", ""))
    if value in _EN_NUM:
        return _EN_NUM[value]
    if value in _EN_TENS:
        return _EN_TENS[value]
    if value in _KO_NUM:
        return _KO_NUM[value]
    if value in _KO_TENS:
        return _KO_TENS[value]
    compact = value.replace(" ", "")
    for k, n in _KO_TENS.items():
        tail = compact[len(k) :]
        if compact.startswith(k) and tail in _KO_NUM and 1 <= _KO_NUM[tail] <= 9:
            return n + _KO_NUM[tail]
    parts = re.split(r"[- ]", value)
    if (
        len(parts) == 2
        and parts[0] in _EN_TENS
        and parts[1] in _EN_NUM
        and 1 <= _EN_NUM[parts[1]] <= 9
    ):
        return _EN_TENS[parts[0]] + _EN_NUM[parts[1]]
    return None


def _cardinal_mentions(text):
    for m in re.finditer(
        r"(?<![\w.,+-])(" + _CARDINAL + r")(?![A-Za-z0-9_.,-])", text, re.I
    ):
        # Korean numeral prefixes in ordinary nouns (e.g. 세상) are not counts.
        if (
            m.end() < len(text)
            and re.match(r"[가-힣]", text[m.end()])
            and not re.match(_KO_UNIT, text[m.end() :])
        ):
            continue
        yield m


def _source_cardinals(text):
    for m in _cardinal_mentions(text):
        n = _cardinal(m[1])
        if n is not None and n > 0:
            yield n


def _unit_schema(texts, source=None):
    extent = max((len(t) for t in texts.values()), default=1)
    # A unit has disjoint input/result witnesses; every word-boundary source
    # occurrence is finite. A whole source's maximum is only an optional
    # frontier, not an obligation to generate every possible unit.
    lengths = [max(1, len(re.findall(r"\w+|[^\w\s]", t))) for t in texts.values()]
    total = max(1, sum(lengths))
    input_max = max(lengths, default=1)
    text = token_budgeted_text()
    quantities = sorted({1} | {n for t in texts.values() for n in _source_cardinals(t)})
    input_ = _record(
        {
            "quote": text,
            "occurrence": {"type": "integer", "enum": list(range(extent))},
            "quantity": {"type": "integer", "enum": quantities},
        }
    )

    def bounded(items, maximum):
        return (
            {"type": "array", "items": items, "minItems": 1, "maxItems": 1}
            if maximum == 1
            else token_budgeted_array(items, min_items=1, source_max_items=maximum)
        ) | {"uniqueItems": True}

    unit = _record(
        {
            "source_ref": {"type": "string", "enum": sorted(texts)},
            "clause": text,
            "result_quote": text,
            "inputs": bounded(input_, input_max),
        }
    )
    axes = _axis_candidates(source) if source is not None else {}
    if axes:
        # Optional parameterization retains the old literal topology. No new
        # authority is acquired by selecting a catalogue-derived case.
        unit["properties"]["axis_ref"] = {"type": "string", "enum": sorted(axes)}
    return _record({"units": bounded(unit, total)})


def _exact_interval(text, quote):
    start = text.find(quote)
    if not quote.strip() or start < 0 or text.find(quote, start + 1) >= 0:
        raise TransferContractRejected("SOURCE_TRANSFER_WITNESS_NOT_UNIQUE")
    return start, start + len(quote)


def _occurrences(text, quote):
    if not isinstance(quote, str) or not quote.strip():
        return []
    found = []
    for m in re.finditer(re.escape(quote), text):
        a, b = m.span()
        # ASCII identifiers/words cannot match their substring in another word.
        if (
            a
            and re.match(r"[A-Za-z0-9_]", quote[0])
            and re.match(r"[A-Za-z0-9_]", text[a - 1])
        ):
            continue
        if (
            b < len(text)
            and re.match(r"[A-Za-z0-9_]", quote[-1])
            and re.match(r"[A-Za-z0-9_]", text[b])
        ):
            continue
        # Korean stems allow attached grammatical particles but not a larger
        # nominal's substring; numbers/counters are checked separately.
        if a and re.match(r"[가-힣]", quote[0]) and re.match(r"[가-힣]", text[a - 1]):
            continue
        if (
            b < len(text)
            and re.match(r"[가-힣]", quote[-1])
            and re.match(r"[가-힣]", text[b])
        ):
            if not re.match(
                r"(?:으로|에서|부터|까지|에게|께서|에는|을|를|은|는|이|가|의|에|와|과|로|도|만)(?![가-힣])",
                text[b:],
            ):
                continue
        found.append((a, b))
    return found


def _source_quantity(clause, start, end):
    """Read a local cardinal attached to the selected material occurrence.

    Bare mention permits only one (semantic review still verifies actual
    consumption). Unsupported ranges, alternatives, or nonlocal numbers never
    justify multiple units. This is deliberately not a general language parser.
    """
    before, after = clause[:start], clause[end:]
    b = re.search(
        r"(?<![\w.,+-])(" + _CARDINAL + r")\s+(?:(?:" + _EN_UNIT + r")\s+of\s+)?$",
        before,
        re.I,
    )
    a = re.match(
        r"\s*(?:[x×]\s*("
        + _CARDINAL
        + r")(?![\w.,-])|("
        + _CARDINAL
        + r")\s*"
        + _KO_UNIT
        + r")",
        after,
        re.I,
    )
    prefix = before[: b.start()] if b else before
    if re.search(
        r"(?:"
        + _CARDINAL
        + r"|"
        + _UNSUPPORTED_CARDINAL
        + r")\s*(?:-|–|~|/|or|to|또는|혹은|에서|and)\s*$",
        prefix,
        re.I,
    ):
        raise TransferContractRejected("SOURCE_TRANSFER_QUANTITY_AMBIGUOUS")
    if re.search(
        r"(?:\b" + _MODIFIER + r"\s+|(?:여러|몇|약|최소|최대|각각)\s*)$", prefix, re.I
    ):
        raise TransferContractRejected("SOURCE_TRANSFER_QUANTITY_AMBIGUOUS")
    if re.search(
        r"(?<![\w])"
        + _UNSUPPORTED_CARDINAL
        + r"\s+(?:(?:"
        + _EN_UNIT
        + r")\s+of\s+)?$",
        before,
        re.I,
    ):
        raise TransferContractRejected("SOURCE_TRANSFER_QUANTITY_AMBIGUOUS")
    n1 = _cardinal(b[1]) if b else None
    n2 = _cardinal(a[1] or a[2]) if a else None
    if (b and n1 is None) or (a and n2 is None):
        raise TransferContractRejected("SOURCE_TRANSFER_QUANTITY_AMBIGUOUS")
    # A simple numeral match cannot hide a preceding unsupported scale or
    # numeric range/modifier. Adjacent malformed numeric markers are rejected.
    if b and re.search(
        r"(?:[0-9.,+-]|" + _UNSUPPORTED_CARDINAL + r")\s*$", prefix, re.I
    ):
        raise TransferContractRejected("SOURCE_TRANSFER_QUANTITY_AMBIGUOUS")
    if not b and re.search(r"(?<!\w)[+-]?[0-9][0-9.,+-]*\s*$", before):
        raise TransferContractRejected("SOURCE_TRANSFER_QUANTITY_AMBIGUOUS")
    if not a and re.match(r"\s*[x×]\s*[+-]?[0-9]", after):
        raise TransferContractRejected("SOURCE_TRANSFER_QUANTITY_AMBIGUOUS")
    if n1 is not None and n2 is not None and n1 != n2:
        raise TransferContractRejected("SOURCE_TRANSFER_QUANTITY_AMBIGUOUS")
    value = n1 if n1 is not None else n2 if n2 is not None else 1
    if value <= 0:
        raise TransferContractRejected("SOURCE_TRANSFER_QUANTITY_NOT_POSITIVE")
    return value


def _validate_input_witness(clause, item, source, forbidden):
    quote, ordinal, quantity = item["quote"], item["occurrence"], item["quantity"]
    matches = _occurrences(clause, quote)
    if type(ordinal) is not int or not 0 <= ordinal < len(matches):
        raise TransferContractRejected("SOURCE_TRANSFER_PORT_WITNESS_DRIFT",
            diagnostic={"field": "occurrence", "available_spans": matches,
                        "expected": "Select a literal occurrence of the material quote."})
    a, b = matches[ordinal]
    # The material witness cannot absorb an attached count. Numbered declared
    # identities remain legal only through exact same-owner port evidence.
    cardinals = list(_cardinal_mentions(quote))
    unsupported = re.search(r"(?<![\w])" + _UNSUPPORTED_CARDINAL + r"(?![\w])", quote, re.I)
    if (cardinals or unsupported) and (source is None or _known_port(quote, source) is None):
        raise TransferContractRejected("SOURCE_TRANSFER_QUANTITY_WITNESS_MUST_BE_SEPARATE",
            diagnostic={"field": "quote", "source_span": [a, b],
                        "embedded_cardinal_spans": [list(m.span()) for m in cardinals],
                        "expected": "Quote the exact material without its attached cardinal; "
                                    "retain that cardinal only in the quantity field."})
    if any(a < y and x < b for x, y in forbidden):
        raise TransferContractRejected("SOURCE_TRANSFER_PORT_WITNESS_OVERLAP",
            diagnostic={"field": "quote", "source_span": [a, b],
                        "occupied_spans": forbidden,
                        "expected": "Disjoint material and result occurrences."})
    expected = _source_quantity(clause, a, b) if type(quantity) is int else "integer quantity"
    if quantity != expected or type(quantity) is not int:
        raise TransferContractRejected("SOURCE_TRANSFER_QUANTITY_DRIFT",
            diagnostic={"field": "quantity", "source_span": [a, b],
                        "expected": expected, "observed": quantity})
    return a, b


def _validate_unit_witness(texts, unit, source, occupied):
    ref, clause = unit["source_ref"], unit["clause"]
    if ref not in texts:
        raise TransferContractRejected("SOURCE_TRANSFER_WITNESS_DRIFT",
            diagnostic={"field": "source_ref", "expected": "Owned source reference."})
    start, end = _exact_interval(texts[ref], clause)
    spans = occupied.setdefault(ref, [])
    if any(start < b and a < end for a, b in spans):
        raise TransferContractRejected("SOURCE_TRANSFER_WITNESS_OVERLAP",
            diagnostic={"field": "clause", "source_span": [start, end], "occupied_spans": spans})
    spans.append((start, end))
    result_spans = _occurrences(clause, unit["result_quote"])
    if not result_spans:
        raise TransferContractRejected("SOURCE_TRANSFER_PORT_WITNESS_DRIFT",
            diagnostic={"field": "result_quote", "expected": "Literal result in the clause."})
    consumed = []
    for index, item in enumerate(unit["inputs"]):
        try:
            consumed.append(_validate_input_witness(clause, item, source, consumed + result_spans))
        except TransferContractRejected as error:
            error.diagnostic.update(input_index=index, candidate_input=deepcopy(item))
            raise


def _validate_units(texts, units, source=None):
    occupied = {}
    for index, unit in enumerate(units):
        try:
            _validate_unit_witness(texts, unit, source, occupied)
        except TransferContractRejected as error:
            error.diagnostic.update(unit_index=index, source_ref=unit["source_ref"],
                                    clause=unit["clause"], source_text=texts.get(unit["source_ref"]))
            raise


def _validate_transfer_candidate(stage, candidate, check):
    try:
        return check()
    except TransferContractRejected as error:
        error.bind_candidate(stage, candidate)
        raise


def _prior_repair_context(rejection):
    if rejection is None:
        return {"prior_rejection": None}
    return {"prior_rejection": str(rejection),
            "prior_repair_evidence": rejection.repair_evidence()}


def _axis_candidates(source):
    """Exact typed source guard paths; never infer a state axis from item IDs.

    A single positive equality between an authoritative state and an input
    context is supported. The full source transition remains authoritative.
    Disjunctions, negation, compound independently varying axes, or multiple
    nonidentical guards cannot be compiled by this narrow instantiator.
    """
    found = {}
    for i, record in _owned_execution_records(source, source["exact_source_record"]["source_requirement_id"]):
        guard = record.get("guard")
        def visit(node, path):
            if not isinstance(node, dict):
                return
            if node.get("kind") == "and":
                for j, term in enumerate(node.get("terms", [])):
                    visit(term, f"{path}.terms[{j}]")
            elif node.get("kind") == "compare" and node.get("op") == "==":
                left, right = node.get("left"), node.get("right")
                if not isinstance(left, dict) or not isinstance(right, dict):
                    return
                if {left.get("kind"), right.get("kind")} != {"state_ref", "context_ref"}:
                    return
                state, context, side = (left, right, "left") if left["kind"] == "state_ref" else (right, left, "right")
                if not all(isinstance(x.get("name"), str) and x["name"].strip() for x in (state, context)):
                    return
                found[path + "." + side + ".name"] = {"state": state["name"], "context": context["name"],
                                                        "guard": deepcopy(guard), "record": deepcopy(record)}
        visit(guard, f"execution[{i}].record.guard")
    if len(found) != 1:
        return {}
    # When the source itself provides a typed finite state declaration, its
    # exact values supersede the weaker material-role value candidates.
    from .structured_state_runtime import finite_state_values
    axis = next(iter(found.values()))
    declared = {
        tuple(finite_state_values(record))
        for _, record in _owned_transfer_source_records(source)
        if isinstance(record, dict) and record.get("name") == axis["state"]
    }
    declared.discard(())
    if len(declared) > 1:
        return {}
    axis["declared_values"] = list(next(iter(declared))) if declared else []
    return found


def _case_catalogue(source):
    """Catalogue is identity evidence only; exact source owns action authority."""
    owner = source["exact_source_record"]["source_requirement_id"]
    owned = [r for _, r in _owned_execution_records(source, owner)]
    rows = {}
    for target in source.get("materialized_item_targets", []):
        name = target.get("id")
        if not isinstance(name, str) or name in rows:
            raise TransferContractRejected("SOURCE_TRANSFER_CASE_IDENTITY_AMBIGUOUS")
        if not isinstance(target.get("role"), str) or not target["role"].strip():
            continue
        direct = owner in target.get("requirement_refs", [])
        linked = False
        for clause in target.get("source_clauses", []):
            if not isinstance(clause, str) or not clause.startswith("Implement gameplay obligation "):
                continue
            _, sep, value = clause.partition(": ")
            if not sep:
                continue
            try:
                witness = json.loads(value)
            except (ValueError, TypeError):
                continue
            # Match complete original same-owner record, never a similar text
            # clause or a bare provenance ID.
            if isinstance(witness, dict) and witness in owned:
                linked = True
                break
        if direct or linked:
            rows[name] = {**target, "_direct": direct, "_linked": linked}
    return rows


def _case_value_tokens(role):
    # Closed literal tokens; only the independently reviewed axis values are
    # admitted. Preserve exact spelling for the eventual typed guard; do
    # not silently lower-case a state enum. Evidence comparison may ignore
    # capitalization of natural-language role labels.
    return sorted(set(re.findall(r"[^\W_]+(?:[_-][^\W_]+)*|[^\W_]+", role, re.UNICODE)))


def _role_has_value(role, value):
    return value.casefold() in {token.casefold() for token in _case_value_tokens(role)}


def _eligible_case_inputs(catalogue, result_row):
    return sorted(key for key, item in catalogue.items() if item["_direct"] or (
        item["_linked"] and set(item.get("requirement_refs", []))
        & set(result_row.get("requirement_refs", []))))


def _varying_material_roles(source, unit, catalogue, inputs, fixed_result):
    known_ports = {_known_port(quote, source) for quote in _inputs(unit).values()}
    if None not in known_ports:
        return []
    invariant = known_ports | {fixed_result}
    return [catalogue[key]["role"] for key in inputs if key not in invariant]


def _distinct_material_value_candidates(roles):
    """Literal evidence that distinguishes material alternatives, not shared role words."""
    if len(roles) < 2:
        return []
    tokens = {token for role in roles for token in _case_value_tokens(role)}
    return sorted(token for token in tokens if
                  any(_role_has_value(role, token) for role in roles)
                  and not all(_role_has_value(role, token) for role in roles))


def _case_result_value_candidates(source, unit, axis, catalogue, name, inputs):
    fixed_result = _known_port(unit["result_quote"], source)
    declared = axis["declared_values"]
    if fixed_result is None:
        role = catalogue[name]["role"]
        return (sorted(v for v in declared if _role_has_value(role, v))
                if declared else _case_value_tokens(role))
    if fixed_result != name:
        return []
    # A literal same-owner result may be constant across source-state cases.
    # Its generic role need not distinguish the varying consumed material.
    roles = _varying_material_roles(source, unit, catalogue, inputs, fixed_result)
    if declared:
        return sorted(v for v in declared if not roles or
                      any(_role_has_value(role, v) for role in roles))
    if len(roles) >= 2:
        return _distinct_material_value_candidates(roles)
    # No material-alternative vocabulary is identifiable here. Preserve the
    # existing result-role evidence path rather than inventing new state values.
    return _case_value_tokens(catalogue[name]["role"])


def _case_entry(source, unit, axis, catalogue, name, row):
    inputs = _eligible_case_inputs(catalogue, row)
    values = _case_result_value_candidates(source, unit, axis, catalogue, name, inputs)
    if not values:
        return {"type": "array", "items": {"type": "string"}, "minItems": 0, "maxItems": 0}
    case = _record({"value": {"type": "string", "enum": values},
                    "inputs": _record({key: {"type": "string", "enum": inputs} for key in _inputs(unit)})})
    return token_budgeted_array(case, min_items=0, source_max_items=len(values)) | {"uniqueItems": True}


def _case_schema(source, units):
    catalogue = _case_catalogue(source)
    outputs = {key: row for key, row in sorted(catalogue.items()) if row["_direct"]}
    if not outputs:
        raise TransferContractRejected("SOURCE_TRANSFER_CASE_DOMAIN_UNAVAILABLE")
    fields = {}
    for i, unit in enumerate(units):
        if "axis_ref" not in unit:
            continue
        axis = _axis_candidates(source).get(unit["axis_ref"])
        if axis is None:
            raise TransferContractRejected("SOURCE_TRANSFER_CASE_AXIS_DRIFT")
        fields[f"u{i}"] = _record({name: _case_entry(source, unit, axis, catalogue, name, row)
                                   for name, row in outputs.items()})
    return _record(fields)

def _case_domain_schema(source, units):
    """Independent admissible domain manifest, no proposed port mappings."""
    case_schema = _case_schema(source, units)
    return _record({
        key: _record({
            target: (token_budgeted_array(
                entry["items"]["properties"]["value"], min_items=0,
                source_max_items=entry["maxItems"]
            ) | {"uniqueItems": True}) if entry["maxItems"] else entry
            for target, entry in field["properties"].items()
        })
        for key, field in case_schema["properties"].items()
    })


def _case_mapping_schema(source, units, domain):
    """Bind the mapping actor to the separately authored exact value manifest."""
    schema = _case_schema(source, units)
    for template, targets in domain.items():
        for result, values in targets.items():
            entry = schema["properties"][template]["properties"][result]
            entry["minItems"] = entry["maxItems"] = len(values)
            if values:
                entry["items"]["properties"]["value"]["enum"] = list(values)
    return schema


def _validate_case_domain_coverage(cases, domain):
    for template, targets in domain.items():
        for result, values in targets.items():
            actual = [case["value"] for case in cases[template][result]]
            if sorted(actual) != sorted(values):
                raise TransferContractRejected("SOURCE_TRANSFER_CASE_DOMAIN_COVERAGE_DRIFT",
                    diagnostic={"field": "value", "template": template, "result": result,
                                "expected_domain": values, "observed_values": actual})


def _require_unambiguous_case_result(source, unit, catalogue, result, value):
    known = _known_port(unit["result_quote"], source)
    if known is not None:
        if known != result:
            raise TransferContractRejected("SOURCE_TRANSFER_CASE_KNOWN_PORT_DRIFT")
        return
    if any(other != result and _role_has_value(row["role"], value)
           for other, row in catalogue.items() if row["_direct"]):
        raise TransferContractRejected("SOURCE_TRANSFER_CASE_VALUE_AMBIGUOUS")


def _expand_cases(source, units, cases, domain=None):
    if not any("axis_ref" in unit for unit in units):
        if cases or domain:
            raise TransferContractRejected("SOURCE_TRANSFER_UNEXPECTED_CASES")
        return units
    schema = _case_schema(source, units)
    try:
        Draft202012Validator(schema).validate(cases)
        Draft202012Validator(_case_domain_schema(source, units)).validate(domain)
    except ValidationError as error:
        raise TransferContractRejected("SOURCE_TRANSFER_CASE_SCHEMA_REJECTED: " + error.message) from error
    _validate_case_domain_coverage(cases, domain)
    catalogue, axes = _case_catalogue(source), _axis_candidates(source)
    expanded = []
    for i, unit in enumerate(units):
        if "axis_ref" not in unit:
            expanded.append(unit)
            continue
        if unit["axis_ref"] not in axes:
            raise TransferContractRejected("SOURCE_TRANSFER_CASE_AXIS_DRIFT")
        axis = axes[unit["axis_ref"]]
        # The exact state name must be present in the transfer clause. A guard
        # of another source action cannot be borrowed just because owner matches.
        if not _occurrences(unit["clause"], axis["state"]):
            raise TransferContractRejected("SOURCE_TRANSFER_CASE_AXIS_OUTSIDE_WITNESS")
        seen = set()
        before = len(expanded)
        for result, items in sorted(cases[f"u{i}"].items()):
            for item in items:
                value = item["value"]
                if value.casefold() in seen:
                    raise TransferContractRejected("SOURCE_TRANSFER_CASE_DUPLICATE_VALUE")
                seen.add(value.casefold())
                # A state value must be distinguishable within this finite
                # source-linked result family, not just a shared generic noun.
                _require_unambiguous_case_result(source, unit, catalogue, result, value)
                for key, material in item["inputs"].items():
                    target = catalogue[material]
                    known = _known_port(_inputs(unit)[key], source)
                    if known is not None and known != material:
                        raise TransferContractRejected("SOURCE_TRANSFER_CASE_KNOWN_PORT_DRIFT")
                    # Generic input must share actual axis value evidence. An
                    # exact explicitly named invariant input need not vary.
                    if known != material and not _role_has_value(target["role"], value):
                        raise TransferContractRejected("SOURCE_TRANSFER_CASE_VALUE_PORT_DRIFT")
                expanded.append({**unit, "_case": {"result": result, "inputs": item["inputs"],
                                  "value": value, "state": axis["state"], "context": axis["context"],
                                  "source_guard": axis["guard"]}})
        if len(expanded) == before:
            raise TransferContractRejected("SOURCE_TRANSFER_CASE_DOMAIN_UNRESOLVED")
        if axis["declared_values"]:
            # This narrow compiler supports total families over an explicit
            # source enum. An unmaterialized state or a partial family must
            # be represented by different source evidence, not dropped.
            if seen != {v.casefold() for v in axis["declared_values"]}:
                raise TransferContractRejected("SOURCE_TRANSFER_CASE_DECLARED_DOMAIN_INCOMPLETE")
    return expanded

def _known_port(quote, source):
    # Exact vanilla IDs and exact spelling of a declared same-owner item are
    # stable identities. Do not derive a registry ID from a semantic category.
    if re.fullmatch(r"minecraft:[a-z0-9_./-]+", quote):
        return quote
    owner = source["exact_source_record"].get("source_requirement_id")
    if owner and re.fullmatch(r"[A-Za-z][A-Za-z0-9 _-]+", quote):
        name = canonical_spec_id(quote)
        if any(
            row["id"] == name and owner in row.get("requirement_refs", ())
            for row in source["materialized_item_targets"]
        ):
            return name
    return None


def _port_schema(quote, source, generic):
    known = _known_port(quote, source)
    return {"const": known} if known is not None else generic


def _inputs(unit):
    return {
        "i" + str(i): quote
        for i, quote in enumerate(
            dict.fromkeys(item["quote"] for item in unit["inputs"])
        )
    }


def _binding_schema(source, units, runtime_only):
    generic = _item_ref(source)
    fields = {}
    for index, unit in enumerate(units):
        case = unit.get("_case")
        fields["u" + str(index)] = _record(
            {
                "execution_owner": (
                    {"const": "runtime_action"}
                    if runtime_only or case
                    else {
                        "type": "string",
                        "enum": ["runtime_action", "vanilla_recipe"],
                    }
                ),
                "kind": {
                    "type": "string",
                    "enum": ["crafting_recipe", "smelting_recipe"],
                },
                "inputs": _record(
                    {
                        key: ({"const": case["inputs"][key]} if case else _port_schema(quote, source, generic))
                        for key, quote in _inputs(unit).items()
                    }
                ),
                "result": {"const": case["result"]} if case else _port_schema(unit["result_quote"], source, generic),
                "runtime_details": token_budgeted_text({"type": "string"}),
            }
        )
    return _record(fields)


def _port_id(port, occupied):
    if isinstance(port, str):
        return port
    name = port["new_item_id"]
    if name in occupied or not port["role"].strip():
        raise TransferContractRejected("SOURCE_TRANSFER_NEW_ITEM_ID_CONFLICT: " + name)
    return name


def _assert_expansion_capacity(unit, by_quote):
    import sys
    from .model_runtime_performance import _available_memory_bytes
    from .runtime_memory_watchdog import _cgroup_memory

    # Physical list ABI, resolved ID list, deepcopy/storage and later JSON
    # materialization all coexist. Account the concrete port payload on this host.
    def bytes_for(value):
        if isinstance(value, dict):
            return sys.getsizeof(value) + sum(
                bytes_for(k) + bytes_for(v) for k, v in value.items()
            )
        if isinstance(value, (list, tuple)):
            return sys.getsizeof(value) + sum(bytes_for(v) for v in value)
        return sys.getsizeof(value)

    pointer = sys.getsizeof([None]) - sys.getsizeof([])
    estimate = sum(
        item["quantity"]
        * (
            3 * pointer
            + bytes_for(by_quote[item["quote"]])
            + 2 * len(json.dumps(by_quote[item["quote"]], ensure_ascii=True))
        )
        for item in unit["inputs"]
    )
    available = _available_memory_bytes()
    current, limit, _ = _cgroup_memory()
    capacities = [
        n
        for n in (available, max(0, limit - current) if limit > 0 else None)
        if n is not None
    ]
    if estimate > sys.maxsize or capacities and estimate > min(capacities) // 4:
        raise TransferContractRejected(
            "SOURCE_TRANSFER_RUNTIME_EXPANSION_CAPACITY_INSUFFICIENT"
        )
    # A host without measurable memory can still enforce native arity. For
    # unconstrained runtime output no safe allocation is proven.
    if not capacities and estimate > sys.getsizeof(unit) + sum(
        bytes_for(x) for x in by_quote.values()
    ):
        raise TransferContractRejected(
            "SOURCE_TRANSFER_RUNTIME_EXPANSION_CAPACITY_UNKNOWN"
        )


def _project_unit(unit, binding, occupied):
    # Host expansion owns count: identical source occurrences share one port.
    by_quote = {quote: binding["inputs"][key] for key, quote in _inputs(unit).items()}
    output = deepcopy(binding["result"])
    owner, kind, details = (
        binding["execution_owner"],
        binding["kind"],
        binding["runtime_details"],
    )
    case = unit.get("_case")
    if case:
        if owner != "runtime_action" or binding["result"] != case["result"] or binding["inputs"] != case["inputs"]:
            raise TransferContractRejected("SOURCE_TRANSFER_CASE_FIXED_BINDING_DRIFT")
        # Canonical condition metadata survives the existing five-key ABI.
        # Execution authority and any other original guard terms remain in
        # the real source contract; this does not assert compiled execution.
        details = json.dumps({"parameter_condition": {"kind": "and", "terms": [
            deepcopy(case["source_guard"]),
            {"kind": "compare", "op": "==", "left": {"kind": "state_ref", "name": case["state"]},
             "right": {"kind": "literal", "value": case["value"]}},
        ]}, "details": details}, ensure_ascii=False, sort_keys=True)
    count = sum(item["quantity"] for item in unit["inputs"])
    if owner == "vanilla_recipe" and (
        details or count > (1 if kind == "smelting_recipe" else 9)
    ):
        raise TransferContractRejected("SOURCE_TRANSFER_NATIVE_FORMAT_INVALID")
    # Native arity is checked before allocating a physical ingredient list.
    if owner != "vanilla_recipe":
        _assert_expansion_capacity(unit, by_quote)
    inputs = [
        deepcopy(by_quote[item["quote"]])
        for item in unit["inputs"]
        for _ in range(item["quantity"])
    ]
    row = {
        "execution_owner": owner,
        "kind": kind,
        "ingredients": inputs,
        "result": output,
        "runtime_details": details,
    }
    resolved = (
        owner,
        kind,
        [_port_id(port, occupied) for port in inputs],
        _port_id(output, occupied),
        details,
    )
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
        raise TransferContractRejected("SOURCE_TRANSFER_SCHEMA_REJECTED: " + error.message,
            stage=description, rejected_candidate=answer,
            diagnostic={"field_path": list(error.absolute_path),
                        "schema_path": list(error.absolute_schema_path),
                        "expected": error.message}) from error
    return answer


def _author_contract(generate, router, source, texts, runtime_only, occupied, rejection):
    axes = _axis_candidates(source)
    feedback = _prior_repair_context(rejection)
    units = _infer(generate, router, _unit_schema(texts, source), {
        "source": source, "source_texts": texts, "parameter_axes": axes,
        **feedback,
    }, "Partition the exact resource into its complete set of independent physical inventory "
       "conversion templates before selecting any registry item. A generic source clause that "
       "defines a family is authored ONCE, with axis_ref selected from parameter_axes if its "
       "exact typed source state determines the concrete cases. Do not copy the template for "
       "each case; a separate stage will expand concrete cases. A literal unit is one executable mapping "
       "to one physical result, not the registry/service that resolves it. Preserve separate "
       "alternatives. Each input has an exact material quote, zero-based ordinal among its literal occurrences in the clause, and integer quantity grounded by the immediately attached source cardinal (bare item only one, never guess). Never repeat the same occurrence to express a count. Copy "
       "a unique minimal exact clause from one source_ref, and copy its exact result and "
       "consumed material phrases from that clause. Do not count summary descriptions twice, "
       "merge separate alternatives, include nonconsumed context, or invent a source quote. "
       "Material quote excludes the attached cardinal; count belongs only in quantity. "
       "When prior_repair_evidence exists, correct the actual rejected candidate and "
       "diagnostic using the same owned source. Preserve other valid witnesses. "
       "Registry definitions, the original requirement, and exact same-owner execution "
       "records may supply missing source detail. Context does not independently grant "
       "this resource authority over a different action. Do not invent absent material facts.",
       "Partition source-owned transfer units")["units"]
    _validate_transfer_candidate("Partition source-owned transfer units", {"units": units},
        lambda: _validate_units(texts, units, source))
    cases, domain = {}, {}
    if any("axis_ref" in unit for unit in units):
        domain = _infer(generate, router, _case_domain_schema(source, units), {
            "source": source, "templates": units, "parameter_axes": axes, **feedback,
        }, "Determine the complete applicable finite source axis value domain for each candidate "
           "result independently, before choosing any input mapping. Use literal concrete value "
           "evidence and exact source authority. Empty means not an applicable result; reject "
           "unsupported state values and never assume a generic shared role word is a state value. "
           "An exact fixed output can receive multiple distinct domain values grounded in the "
           "same-owner varying consumed material roles, even when its own role is invariant. "
           "Do not invent a domain from a target ID. Include every source-defined applicable case, "
           "including multiple distinct conditions for one result when supported.", "Determine source transfer case domain")
        cases = _infer(generate, router, _case_mapping_schema(source, units, domain), {
            "source": source, "templates": units, "parameter_axes": axes,
            "admitted_case_domain": domain, **feedback,
        }, "Instantiate each generic transfer using concrete existing declared inventory IDs. "
           "For every candidate result key return every applicable source-defined axis value "
           "with its exact matching consumed item IDs, or an empty array only if not an "
           "applicable result. Use the exact admitted_case_domain values once each. A value "
           "distinguishes each varying material or result role, not a generic category name. "
           "A literal fixed result may be identical across distinct input-state values. "
           "The owned typed guard defines the axis; "
           "identity evidence never authorizes another action. Do not invent missing variants "
           "or source values. Include all actual cases without duplicates.", "Instantiate exact source transfer cases")
    templates = units
    units = _validate_transfer_candidate("Instantiate exact source transfer cases",
        {"units": templates, "domain": domain, "cases": cases},
        lambda: _expand_cases(source, templates, cases, domain))
    bindings = _infer(generate, router, _binding_schema(source, units, runtime_only), {
        "source": source, "units": {"u" + str(i): {**u, "input_ports": _inputs(u)}
                                      for i, u in enumerate(units)},
        **feedback,
    }, "Bind every fixed unit to actual physical inventory items. Select existing IDs for "
       "the same item, or declare a genuinely absent item at its exact port. A result is not "
       "a service, recipe key or registry. A harvested input is not its finished output. "
       "The host owns row count and multiplicity; do not introduce additional conversions. "
       "Preserve each unit's conditions, metadata and execution authority in runtime_details; "
       "only independently executable ordinary native recipes may use vanilla_recipe with empty details.",
       "Bind fixed source transfer ports")
    rows = _validate_transfer_candidate("Bind fixed source transfer ports",
        {"units": units, "bindings": bindings}, lambda: _project_rows(units, bindings, occupied))
    review = _infer(generate, router, _review_schema(units), {"source": source, "templates": templates, "domain": domain, "cases": cases, "units": units, "rows": rows},
        "Independently verify all source-defined conversions, including missing alternatives. "
        "Check that each unit is exactly one real inventory conversion and each bound input, "
        "multiplicity, output, execution owner and runtime metadata matches its exact source. "
        "Independently classify every candidate result, including those with empty case arrays, "
        "and reject if any actual source-defined axis value, identity, or condition is omitted, "
        "unsupported, or ambiguous. Check concrete case value means the source state, not just "
        "a matching word. A proposed row or registered item is not its own evidence. Reject conflated alternatives, "
        "wrong physical roles, incomplete source coverage and lost conditions. Use complete and "
        "exact only for an entirely faithful collection.", "Admit source-bound material collection")
    contract = {"units": templates, "domain": domain, "cases": cases, "bindings": bindings, "review": review}
    _validate_transfer_candidate("Admit source-bound material collection", {**contract, "rows": rows},
        lambda: _require_review(review))
    return contract


def _replay(source, texts, runtime_only, occupied, receipt):
    if not isinstance(receipt, dict) or set(receipt) != {"contract", "sha256"}:
        raise TransferContractRejected("SOURCE_TRANSFER_RECEIPT_INVALID")
    contract = receipt["contract"]
    if receipt["sha256"] != digest([VERSION, source, runtime_only, sorted(occupied), contract]):
        raise TransferContractRejected("SOURCE_TRANSFER_RECEIPT_DRIFT")
    units = contract["units"]
    Draft202012Validator(_unit_schema(texts, source)).validate({"units": units})
    _validate_units(texts, units, source)
    units = _expand_cases(source, units, contract["cases"], contract["domain"])
    Draft202012Validator(_binding_schema(source, units, runtime_only)).validate(contract["bindings"])
    Draft202012Validator(_review_schema(units)).validate(contract["review"])
    _require_review(contract["review"])
    return _project_rows(units, contract["bindings"], occupied)


def _author_with_source_repair(generate, router, source, texts, runtime_only, occupied):
    try:
        return _author_contract(generate, router, source, texts, runtime_only, occupied, None)
    except TransferContractRejected as rejection:
        try:
            return _author_contract(generate, router, source, texts, runtime_only, occupied, rejection)
        except TransferContractRejected as error:
            error.repair_attempts = 1
            raise error from rejection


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
    contract = _author_with_source_repair(generate, router, source, texts, runtime_only, occupied)
    receipt = {"contract": contract, "sha256": digest([VERSION, source, runtime_only, sorted(occupied), contract])}
    rows = _replay(source, texts, runtime_only, occupied, receipt)
    if checkpoint is not None:
        checkpoint(key, deepcopy(receipt))
    elif isinstance(progress, dict):
        progress[key] = deepcopy(receipt)
    return rows
