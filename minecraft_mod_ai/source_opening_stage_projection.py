"""Project proven deferred submission out of separately authored openers."""
from __future__ import annotations

import re
from copy import deepcopy

from .source_interaction_partition import PARTITION, validate_partition_rows
from .source_occurrence_integrity import occurrence_family
from .source_open_submit_clauses import nominal_selection_operand

_ACTIVATION = re.compile(
    r"(?:^|(?<=[.!?;])\s+)(?P<activation>(?:on|upon|after)\s+(?:the\s+)?client\s+"
    r"[A-Za-z][A-Za-z0-9_]{0,40}[- ]selection\s+(?:confirmation|submission))\s*,\s*",
    re.I)
_COMMAND = re.compile(r"\bcommand\s+/?([A-Za-z][A-Za-z0-9_:-]*)\b", re.I)
_CALL = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+)\s*\(")
_PAYLOAD = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*(?:Payload|Packet|Message))\b")
_MUTATION = re.compile(r"\b(?:consum\w*|deduct\w*|decrement\w*|increment\w*|grant\w*|"
                       r"insert\w*|remove\w*|mutat\w*)\b", re.I)


def project_opening_behavior_stages(scope, records):
    """Do not merge a duplicate deferred transaction back into the opener.

    The source partition, matching occurrence, outbound payload, explicit
    selection and exact server call must all agree. Original drafts stay
    in an audit receipt; only the approved submit row owns the transaction.
    """
    from .native_inventory_plan import _inventory_write_port
    openings = [row for row in records.values()
                if row.get(PARTITION, {}).get("part") == "open"]
    submits = {row[PARTITION]["original_sha256"]: row for row in records.values()
               if row.get(PARTITION, {}).get("part") == "submit"}
    projections = deepcopy(scope.get("source_opening_stage_projections", {}))
    for opening in openings:
        receipt = opening[PARTITION]
        submit = submits.get(receipt["original_sha256"])
        if submit is None or not nominal_selection_operand(receipt["submission"]):
            continue
        validate_partition_rows([opening, submit])
        calls = set(_CALL.findall(submit["server_action"]["intent"]))
        payloads = set(_PAYLOAD.findall(opening["server_action"]["intent"]))
        if len(calls) != 1 or len(payloads) != 1:
            continue
        command_ids = set(_COMMAND.findall(receipt["native"]))
        family = occurrence_family(opening)
        for row in scope.get("behavior_requirements", ()):
            if row.get("requirement_id") != opening.get("source_requirement_id"):
                continue
            if (occurrence_family(row) != family
                    and not (command_ids & set(_COMMAND.findall(row.get("trigger", ""))))):
                continue
            effect = row.get("effects", "")
            boundaries = list(_ACTIVATION.finditer(effect))
            if len(boundaries) != 1:
                continue
            cut = boundaries[0]
            if nominal_selection_operand(cut["activation"]) != receipt.get("input"):
                continue
            before, after = effect[:cut.start()].strip(), effect[cut.end():].strip()
            if (not before or not after or _MUTATION.search(before)
                    or not payloads <= set(_PAYLOAD.findall(before))
                    or not calls <= set(_CALL.findall(after))):
                continue
            if row.get("state_writes") or any(
                    _inventory_write_port(name, scope.get("behavior_state_bindings", {})) != "player.inventory"
                    for name in row.get("runtime_state_writes", ())):
                raise ValueError("SOURCE_OPENING_STAGE_WRITE_CONFLICT: " + row["behavior_id"])
            original = deepcopy(row)
            row["effects"] = before
            row["intent"] = before
            if "runtime_state_writes" in row:
                row["runtime_state_writes"] = []
            projections[row["behavior_id"]] = {"original_behavior": original,
                "partition_sha256": receipt["original_sha256"],
                "retired_submission_effect": after}
    if projections:
        scope["source_opening_stage_projections"] = projections
