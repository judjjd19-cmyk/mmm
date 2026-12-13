"""Language-neutral source interval compiler for typed execution partitions.

A semantic author selects indices and executable backend ports. The host
owns source preservation, event ABI, identity and state/effect routing.
"""
from __future__ import annotations

import hashlib
import json
import re

SCHEMA = "mmm/source-operation-graph-v2"
AFTER = "net.fabricmc.fabric.api.event.player.PlayerBlockBreakEvents#AFTER"
RETAIN = "retain"
GRANT = "detached_instance_grant"
RESTORE = "detached_instance_grant_restore"
BACKENDS = (GRANT, RESTORE)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                    separators=(",", ":")).encode()).hexdigest()


def detached_event(events):
    matches = []
    for row in events:
        params = tuple(row.get("parameters") or ())
        if (row.get("event_id") == AFTER and row.get("return_type") == "void"
                and len(params) == 5
                and params[0] in ("net.minecraft.world.level.Level", "net.minecraft.server.level.ServerLevel")
                and params[1] in ("net.minecraft.world.entity.player.Player", "net.minecraft.server.level.ServerPlayer")
                and params[2:] == ("net.minecraft.core.BlockPos",
                                    "net.minecraft.world.level.block.state.BlockState",
                                    "net.minecraft.world.level.block.entity.BlockEntity")):
            matches.append(row)
    if len(matches) > 1:
        raise ValueError("SOURCE_OPERATION_EVENT_ABI_AMBIGUOUS")
    return matches[0] if matches else None


def tokens(text):
    return [m.group() for m in re.finditer(r"\S+", text)]


def slice_tokens(text, start, end):
    spans = list(re.finditer(r"\S+", text))
    if type(start) is not int or type(end) is not int or not 0 <= start < end <= len(spans):
        raise ValueError("SOURCE_OPERATION_INTERVAL_INVALID")
    return text[spans[start].start():spans[end - 1].end()]


def source_catalogue(sections, requirement):
    result = {}
    def visit(value, path):
        if isinstance(value, str) and value.strip():
            result[path] = value
        elif isinstance(value, dict):
            for key, child in value.items():
                if key != "source_requirement_id":
                    visit(child, path + "." + key)
        elif isinstance(value, list):
            for i, child in enumerate(value):
                visit(child, path + "[" + str(i) + "]")
    # Only execution-authority records; asset descriptions and save-format
    # details do not establish an independent callback.
    allowed = {
        "behavior_contract": {"actors", "entry_conditions", "outputs", "success_postconditions", "ordering_and_timing"},
        "algorithm": {"steps", "branches", "iterations"},
        "integration": {"entry_points", "responsibilities", "interfaces"},
        "state_model": {"updates", "transitions"},
        "resources_and_ui": {"interactions"},
        "verification": {"success_cases", "failure_cases"},
    }
    for section, data in sorted(sections.items()):
        for concern, rows in sorted(data.get("specification", {}).items()):
            if concern in allowed.get(section, ()) and isinstance(rows, list):
                for i, row in enumerate(rows):
                    if isinstance(row, dict) and row.get("source_requirement_id") == requirement:
                        visit(row, section + "." + concern + "[" + str(i) + "]")
    return result


def decision_schema(effect, catalogue):
    count = len(tokens(effect))
    segment = {"type": "object", "properties": {
        "end": {"type": "integer", "minimum": 1, "maximum": count},
        "owner": {"type": "string", "enum": ["original", "native", "both"]}},
        "required": ["end", "owner"], "additionalProperties": False}
    witness = {"type": "object", "properties": {
        "ref": {"type": "string", "enum": sorted(catalogue)},
        "quote": {"type": "string", "minLength": 1,
                  "maxLength": max((len(value) for value in catalogue.values()), default=1)},
        "role": {"type": "string", "enum": ["activation", "condition", "effect"]}},
        "required": ["ref", "quote", "role"], "additionalProperties": False}
    return {"anyOf": [
        {"type": "object", "properties": {"backend": {"const": RETAIN}},
         "required": ["backend"], "additionalProperties": False},
        {"type": "object", "properties": {
            "backend": {"type": "string", "enum": list(BACKENDS)},
            "segments": {"type": "array", "items": segment, "minItems": 2, "maxItems": count},
            "witnesses": {"type": "array", "items": witness, "minItems": 2, "maxItems": 12}},
         "required": ["backend", "segments", "witnesses"], "additionalProperties": False}]}


def project(original, catalogue, decision):
    from jsonschema import Draft202012Validator
    effect = original["effects"]
    Draft202012Validator(decision_schema(effect, catalogue)).validate(decision)
    if decision["backend"] == RETAIN:
        return None
    start = 0
    text = {"original": [], "native": []}
    exclusive = set()
    for part in decision["segments"]:
        end, owner = part["end"], part["owner"]
        value = slice_tokens(effect, start, end)
        start = end
        if owner != "both":
            exclusive.add(owner)
        for target in text:
            if owner in (target, "both"):
                text[target].append(value)
    if start != len(tokens(effect)) or exclusive != {"original", "native"}:
        raise ValueError("SOURCE_OPERATION_PARTITION_INCOMPLETE")
    evidence, roles = [], set()
    for row in decision["witnesses"]:
        quote = row["quote"]
        if not quote.strip() or quote not in catalogue[row["ref"]]:
            raise ValueError("SOURCE_OPERATION_WITNESS_UNGROUNDED")
        roles.add(row["role"])
        evidence.append((row["role"], row["ref"], quote))
    if not {"activation", "effect"} <= roles or len(evidence) != len(set(evidence)):
        raise ValueError("SOURCE_OPERATION_WITNESS_INCOMPLETE")
    retained = " ".join(text["original"])
    native = " ".join(text["native"])
    native += "\n" + "\n".join(role + " [" + ref + "]: " + quote
                              for role, ref, quote in evidence)
    identity = "behavior_" + digest([original["behavior_id"], SCHEMA, decision])[:20]
    return retained, native, identity, decision["backend"] == RESTORE


def assemble_decision(backend, owners, catalogue, spans):
    """Build the full interval decision from bounded, host-indexed ports.

    No model copies prose, emits Java, supplies a source identity or
    specifies the final partition length. Every token already has one port.
    """
    if backend == RETAIN:
        return {"backend": RETAIN}
    if backend not in BACKENDS or not owners or any(x not in {"O", "N", "B"} for x in owners):
        raise ValueError("SOURCE_OPERATION_PORT_INVALID")
    labels = {"O": "original", "N": "native", "B": "both"}
    segments = []
    for index, owner in enumerate(owners):
        if index + 1 == len(owners) or owners[index + 1] != owner:
            segments.append({"end": index + 1, "owner": labels[owner]})
    witnesses = [{"role": row["role"], "ref": row["ref"],
                  "quote": slice_tokens(catalogue[row["ref"]], row["start"], row["end"])}
                 for row in spans]
    return {"backend": backend, "segments": segments, "witnesses": witnesses}
