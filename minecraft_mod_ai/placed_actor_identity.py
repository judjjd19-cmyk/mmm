"""Read-only identity links from an autonomous instance back to its actual creator.

The actor is an authenticated server-side placement input. A link never grants
an online Player receiver, a write port, a team, or a default player.
"""
from __future__ import annotations

import hashlib
import json
import re

from jsonschema import Draft202012Validator

LINK = "placement_actor"
CAPTURE = "capture_placement_actor"
ENTITY = "net.minecraft.world.level.block.entity.BlockEntity"
_SCOPE = "mmm/placed-creator-read-v1"


def _reads(row, variables):
    player = {v["name"] for v in variables if v["owner"] == "player"}
    return sorted(player.intersection(row.get("state_reads", ())))


def _evidence(row, creators, variables, blocks):
    names = _reads(row, variables)
    if not names or not creators or _reads({"state_reads": row.get("state_writes", ())}, variables):
        return None
    if not all(set(names) <= set(item.get("state_reads", ())) for item in creators):
        return None
    # Bind the decision to the exact source operations, player declarations
    # and family. Model-authored Java, usernames and arbitrary UUIDs are absent.
    def source(item):
        return {k: item.get(k, "") for k in ("behavior_id", "requirement_id", "trigger",
                                             "intent", "effects", "source_quote")}
    return {"schema": _SCOPE, "blocks": sorted(blocks), "reader": source(row),
            "creators": sorted((source(item) for item in creators), key=lambda x: x["behavior_id"]),
            "variables": [v for v in variables if v["name"] in names]}


def _link(evidence):
    encoded = json.dumps(evidence, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return {"reads": sorted(v["name"] for v in evidence["variables"]),
            "creates": [item["behavior_id"] for item in evidence["creators"]],
            "evidence_sha256": hashlib.sha256(encoded.encode()).hexdigest()}


def bind_actor_reads(router, group, rows, decisions, variables):
    creators = [rows[bid] for bid, item in decisions.items() if item["mode"] == "create"]
    for bid in group["sampled"]:
        evidence = _evidence(rows[bid], creators, variables, group["blocks"])
        if not evidence:
            continue
        schema = {"type": "object", "properties": {"identity": {
            "type": "string", "enum": ["placement_actor", "unresolved"]}},
            "required": ["identity"], "additionalProperties": False}
        choice = router.generate_structured_data("planner", [
            {"role": "system", "content": (
                "Identify which player's saved data the recurring block operation reads. "
                "Choose placement_actor only if EVERY listed read refers to the player who "
                "created this specific instance in the listed creation operations. The saved "
                "creator UUID supports state reads only, even offline. A nearby player, a "
                "current operator, a different owner, a team, a live player action or any "
                "unclear relationship requires unresolved. Never choose based on compilation.")},
            {"role": "user", "content": json.dumps(evidence, ensure_ascii=False)}],
            data_name="resolve_placed_actor_" + bid, parameters=schema)
        Draft202012Validator(schema).validate(choice)
        if choice["identity"] == LINK:
            decisions[bid][LINK] = _link(evidence)


def checked_actor_reads(bid, rows, entries, variables, sampled):
    entry = entries[bid]
    link = entry.get(LINK)
    if LINK not in entry:
        return ()
    if bid not in sampled or entry["mode"] != "update":
        raise ValueError("PLACED_ACTOR_READER_DRIFT: " + bid)
    rid = rows[bid]["requirement_id"]
    creators = [rows[key] for key, item in entries.items()
                if item["mode"] == "create" and rows[key]["requirement_id"] == rid]
    evidence = _evidence(rows[bid], creators, variables, entry["blocks"])
    if not evidence or _link(evidence) != link:
        raise ValueError("PLACED_ACTOR_EVIDENCE_DRIFT: " + bid)
    for creator in creators:
        item = entries[creator["behavior_id"]]
        if item["blocks"] != entry["blocks"] or "block.state" not in creator.get("runtime_state_writes", ()):
            raise ValueError("PLACED_ACTOR_CREATOR_DRIFT: " + bid)
    return tuple(link["reads"])


def verified_links(rows, entries, variables, sampled):
    reads = {}
    for bid, entry in entries.items():
        if LINK in entry:
            reads[bid] = checked_actor_reads(bid, rows, entries, variables, sampled)
    return reads


def actor_context(registry, link, inputs, behavior, owners):
    """Read only the approved scalar identity from this generated instance."""
    if not link or not re.fullmatch(r"(?:[A-Za-z_$][\w$]*\.)+[A-Za-z_$][\w$]*", registry):
        return None
    names = sorted({key for key in behavior.get("state_reads", ()) if owners.get(key) == "player"})
    if (not names or names != link["reads"]
            or any(owners.get(key) == "player" for key in behavior.get("state_writes", ()))):
        return None
    entities = [name for kind, name in inputs if kind == ENTITY]
    if len(entities) != 1:
        return None
    return f"{registry}.placementActor({entities[0]})", "toString()"
