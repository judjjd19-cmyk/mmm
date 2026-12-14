"""Split a world-open occurrence from a later, explicit UI transaction.

The source record is immutable in a host receipt. The model only selects
existing clause identities, not new triggers or gameplay effects. This route
is limited to a native open followed by ONE explicit client submission whose
entire transaction occurs after submission; other interactions are retained.
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Mapping
from copy import deepcopy
from hashlib import sha256

from .request_record_ownership import SOURCE_REQUIREMENT, same_action_source, source_trigger_identity
from .source_occurrence_integrity import occurrence_family
from .source_open_submit_clauses import effect_partition, explicit_selection_operand

PARTITION = "source_interaction_partition"
_SPLIT = re.compile(r";\s*|(?<=[.!?])\s+|\n+")
_OPEN = re.compile(r"\b(?:open(?:s|ed|ing)?|display(?:s|ed|ing)?|show(?:s|ing)?)\b", re.I)
_SURFACE = re.compile(r"\b(?:screen|menu|gui|ui|interface|panel|dialog)\b", re.I)
_SUBMIT = re.compile(
    r"\b(?:confirm(?:s|ed|ing)?|press(?:es|ed|ing)?|click(?:s|ed|ing)?|submit(?:s|ted|ting)?)\b"
    r"[^.;]{0,120}\b(?:send(?:s|ing)?|submit(?:s|ted|ting)?|request(?:s|ing)?|confirm(?:s|ed|ing)?)\b", re.I)
_SELECTED = re.compile(r"\b(?:selected|chosen)\s+([A-Za-z_][A-Za-z0-9_]{0,63})\b", re.I)


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _intent(action):
    return action.get("intent") if isinstance(action, Mapping) else action


def _opening(clause):
    return bool(_OPEN.search(clause) and _SURFACE.search(
        re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", clause)))


def _inputs(clause):
    # Only explicit identifier-shaped operands in the actual submit clause.
    # Generic prose such as "chosen recipe" is not a named Java parameter.
    named = list(dict.fromkeys(name for name in _SELECTED.findall(clause)
                              if "_" in name or any(ch.isupper() for ch in name[1:])))
    if not named:
        inferred = explicit_selection_operand(clause)
        if inferred is not None:
            named.append(inferred)
    return named


def _exact_split(record, external_witness=None):
    split = effect_partition(record, occurrence_family)
    if split is not None:
        return split
    if external_witness is not None:
        from .source_external_submission import cross_record_split
        return cross_record_split(record, external_witness, occurrence_family)
    return None


def partition_candidates(record, external_witness=None):
    if PARTITION in record or occurrence_family(record) is None:
        return None
    clauses = {str(i): clause.strip() for i, clause in enumerate(
        _SPLIT.split(str(record.get("trigger") or ""))) if clause.strip()}
    native = [key for key, clause in clauses.items() if occurrence_family(clause) is not None]
    opening = [key for key, clause in clauses.items() if _opening(clause)]
    submit = [key for key, clause in clauses.items()
              if occurrence_family(clause) is None and _SUBMIT.search(clause)]
    if any(int(n) < int(o) < int(s) for n in native for o in opening for s in submit):
        return clauses, native, opening, submit
    split = _exact_split(record, external_witness)
    return (split["clauses"], ["0"], ["1"], ["2"]) if split else None


def _open_intent(opening):
    return ("Open the player interface described by the original clause below. "
            "Do not run the separate submitted transaction at this native occurrence.\n" + opening)


def apply_partition(record, decision, *, external_witness=None):
    if decision.get("decision") == "keep":
        return [deepcopy(record)]
    candidates = partition_candidates(record, external_witness)
    if candidates is None:
        raise ValueError("INTERACTION_PARTITION_SOURCE_MISSING")
    clauses, native, opening, submit = candidates
    n, o, s = (decision.get(key) for key in ("native", "opening", "submission"))
    if (decision.get("decision") != "partition" or n not in native or o not in opening
            or s not in submit or not int(n) < int(o) < int(s)):
        raise ValueError("INTERACTION_PARTITION_BOUNDARY_INVALID")
    split = _exact_split(record, external_witness)
    if split is not None and clauses != split["clauses"]:
        split = None
    selected = decision.get("input")
    available = _inputs(clauses[s])
    if selected != "" and selected not in available:
        raise ValueError("INTERACTION_PARTITION_INPUT_UNGROUNDED")
    if split is not None and available and not split.get("received_operands"):
        if selected == "" and len(available) == 1:
            selected = available[0]
        if selected not in available:
            raise ValueError("INTERACTION_PARTITION_SELECTION_INPUT_REQUIRED")
    original_json = _json(record)
    receipt = {"original_json": original_json,
               "original_sha256": sha256(original_json.encode()).hexdigest(),
               "native": clauses[n], "opening": clauses[o], "submission": clauses[s],
               "input": selected}
    if external_witness is not None:
        if split is None or effect_partition(record, occurrence_family) is not None:
            raise ValueError("INTERACTION_PARTITION_EXTERNAL_WITNESS_INVALID")
        receipt["external_witness"] = _json(external_witness)
    common = {SOURCE_REQUIREMENT: record[SOURCE_REQUIREMENT]}
    # Opening is an independent effect. The complete original server action
    # is carried ONLY by the submitted row, not copied into both callbacks.
    opening_intent = _open_intent(clauses[o])
    if split is not None:
        opening_intent = split["opening_effect"] + "\n" + opening_intent
    world = {**common, "trigger": clauses[n],
             "server_action": {"intent": opening_intent, "inputs": []},
             "client_feedback": clauses[o], PARTITION: {**receipt, "part": "open"}}
    action = deepcopy(record["server_action"])
    if split is not None:
        action = ({**action, "intent": split["submission_effect"]}
                  if isinstance(action, Mapping) else split["submission_effect"])
    ui = {**common, "trigger": clauses[s], "server_action": action,
          "client_feedback": deepcopy(record["client_feedback"]),
          PARTITION: {**receipt, "part": "submit"}}
    return [world, ui]


def validate_partition_rows(rows, *, require_pair=True, sections=None):
    groups = defaultdict(list)
    for row in rows:
        receipt = row.get(PARTITION)
        if receipt is None:
            continue
        raw = receipt["original_json"]
        if sha256(raw.encode()).hexdigest() != receipt["original_sha256"]:
            raise ValueError("INTERACTION_PARTITION_ORIGINAL_DRIFT")
        original = json.loads(raw)
        if PARTITION in original or original.get(SOURCE_REQUIREMENT) != row.get(SOURCE_REQUIREMENT):
            raise ValueError("INTERACTION_PARTITION_OWNER_DRIFT")
        witness = None
        if "external_witness" in receipt:
            witness = json.loads(receipt["external_witness"])
            if _json(witness) != receipt["external_witness"]:
                raise ValueError("INTERACTION_PARTITION_EXTERNAL_WITNESS_DRIFT")
            if sections is not None:
                entries = sections.get("integration", {}).get("specification", {}).get("entry_points", ())
                if sum(row == witness for row in entries) != 1:
                    raise ValueError("INTERACTION_PARTITION_EXTERNAL_WITNESS_MISSING")
        candidates = partition_candidates(original, witness)
        if candidates is None:
            raise ValueError("INTERACTION_PARTITION_SOURCE_MISSING")
        clauses, native, opening, submit = candidates
        by_text = {value: key for key, value in clauses.items()}
        try:
            decision = {"decision": "partition", **{
                key: by_text[receipt[key]] for key in ("native", "opening", "submission")},
                "input": receipt["input"]}
        except KeyError as error:
            raise ValueError("INTERACTION_PARTITION_QUOTE_DRIFT") from error
        expected = apply_partition(original, decision, external_witness=witness)
        part = receipt["part"]
        if part not in {"open", "submit"}:
            raise ValueError("INTERACTION_PARTITION_PART_INVALID")
        match = expected[0 if part == "open" else 1]
        # The separate input metadata may be promoted by the action ABI
        # compiler. The original intent and occurrence are not mutable.
        if (row.get("trigger") != match["trigger"]
                or row.get("client_feedback") != match["client_feedback"]
                or _intent(row.get("server_action")) != _intent(match["server_action"])
                or receipt != match[PARTITION]):
            raise ValueError("INTERACTION_PARTITION_ROW_DRIFT")
        groups[receipt["original_sha256"]].append(part)
    if any(len(parts) != len(set(parts)) or (require_pair and sorted(parts) != ["open", "submit"])
           for parts in groups.values()):
        raise ValueError("INTERACTION_PARTITION_INCOMPLETE")


def _external_witness(record, sections):
    # Never override an already independently classifiable same-row source.
    if partition_candidates(record) is not None:
        return None
    from .source_external_submission import external_witness_for
    return external_witness_for(record, sections, occurrence_family)


def needs_exact_interaction_partition(sections):
    """Do not resume an IR that still executes a proven later submit at open."""
    rows = sections.get("resources_and_ui", {}).get("specification", {}).get("interactions", ())
    for row in rows:
        if not isinstance(row, Mapping) or PARTITION in row:
            continue
        witness = _external_witness(row, sections)
        candidates = partition_candidates(row, witness)
        split = _exact_split(row, witness)
        if candidates is not None and split is not None and candidates[0] == split["clauses"]:
            return True
    return False


def partition_interactions(router, sections, identifiers, *, budget=None, exact_only=False):
    # Exact receive/effect boundaries are source-derived compiler work. They
    # do not depend on a model transport, and can migrate a saved plan.
    has_router = callable(getattr(router, "generate_text", None))
    spec = sections.get("resources_and_ui", {}).get("specification", {})
    rows = spec.get("interactions", ())
    witnesses = [_external_witness(row, sections) if row.get(SOURCE_REQUIREMENT) in identifiers
                 and PARTITION not in row else None for row in rows]
    if not any(row.get(SOURCE_REQUIREMENT) in identifiers and partition_candidates(row, witness)
               for row, witness in zip(rows, witnesses, strict=True)):
        return sections
    from .fixed_template_generation import generate_fixed_template_value
    from .model_output_atomicity_contract import effective_structured_output_token_ceiling
    from jsonschema import Draft202012Validator

    result = deepcopy(sections)
    output = []
    changed = False
    state = result.get("state_model", {}).get("specification", {})
    for row, witness in zip(rows, witnesses, strict=True):
        candidates = partition_candidates(row, witness) if row.get(SOURCE_REQUIREMENT) in identifiers else None
        if candidates is None:
            output.append(deepcopy(row))
            continue
        clauses, native, opening, submit = candidates
        split = _exact_split(row, witness)
        if split is not None and clauses == split["clauses"]:
            # Unique source coordinates own this split, not another model choice.
            names = [] if split.get("received_operands") else _inputs(clauses["2"])
            if len(names) > 1:
                raise ValueError("INTERACTION_PARTITION_SELECTION_INPUT_AMBIGUOUS")
            choice = {"decision": "partition", "native": "0", "opening": "1",
                      "submission": "2", "input": names[0] if names else ""}
        elif exact_only or not has_router:
            # A recovery of an already approved plan must not reopen an
            # ambiguous semantic decision. Only exact source slices migrate.
            output.append(deepcopy(row))
            continue
        else:
            fields = {
                "decision": {"type": "string", "enum": ["keep", "partition"]},
                "native": {"type": "string", "enum": ["", *native]},
                "opening": {"type": "string", "enum": ["", *opening]},
                "submission": {"type": "string", "enum": ["", *submit]},
                "input": {"type": "string", "enum": ["", *dict.fromkeys(
                    name for key in submit for name in _inputs(clauses[key]))]},
            }
            schema = {"type": "object", "properties": fields, "required": list(fields),
                      "additionalProperties": False}
            if budget is not None:
                budget.consume("source_interaction_partition")
            choice = generate_fixed_template_value(
                router, "planner", (
                    {"role": "system", "content": (
                        "The original record may combine a physical world activation with "
                        "a later independent client submission. Select partition ONLY when "
                        "the native occurrence opens an interface and the entire supplied "
                        "server transaction happens AFTER the later explicit submission, "
                        "not on native activation. If the physical action itself must mutate "
                        "gameplay, or there are multiple submitted transactions, select keep. "
                        "Choose only exact native, opening and submission clause IDs from "
                        "the supplied source. If that submission explicitly sends a named "
                        "selected identifier, select its existing name from input choices. "
                        "Do not create additional gameplay effects, arguments, or source clauses.")},
                    {"role": "user", "content": _json({"source": row, "clauses": clauses})},
                ), response_schema=schema, enable_tools=False,
                output_token_ceiling=effective_structured_output_token_ceiling(schema),
                description="Separate source-owned world-open and client-submit occurrences",
            )
            Draft202012Validator(schema).validate(choice)
        parts = apply_partition(row, choice, external_witness=witness)
        output.extend(parts)
        if len(parts) == 1:
            continue
        changed = True
        # Only state rows already tied to the exact original combined
        # trigger are moved to the transaction. Unrelated state is intact.
        for concern in ("updates", "transitions"):
            for effect in state.get(concern, ()):
                if same_action_source(effect, row):
                    effect["trigger"] = source_trigger_identity(parts[1])
    if not changed:
        return sections
    result["resources_and_ui"]["specification"]["interactions"] = output
    validate_partition_rows(output, sections=result)
    return result
