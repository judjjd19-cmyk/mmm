"""Resolve a finite, initialization-owned tag index over registered Java items."""
from __future__ import annotations

import json
import re
from collections.abc import Mapping

from .registry_collection_state import registered_identifiers
from .runtime_registry_projection import _digest, _fields

_BINDINGS = re.compile(
    r"\b(?P<tag>[a-z]+) tag bindings \((?P<items>[a-z0-9_, ]+)\) registered at mod initialization\.?$")
_ENUM = re.compile(r"\(([A-Z][A-Z0-9_]*(?:,\s*[A-Z][A-Z0-9_]*)+)\)")
_UNSAFE = re.compile(r"\b(?:not|never|except|unless|mutable|overwrite\w*|reassign\w*|reload\w*)\b", re.IGNORECASE)


def _records(records, requirement, kind):
    return [entry["record"] for entry in records if isinstance(entry, Mapping)
            and re.fullmatch(rf"resources_and_ui\.{kind}\[\d+\]", str(entry.get("record_ref")))
            and isinstance(entry.get("record"), Mapping)
            and entry["record"].get("source_requirement_id") == requirement]


def _domain(text):
    matches = _ENUM.findall(text)
    if len(matches) != 1:
        return None
    values = [part.strip() for part in matches[0].split(",")]
    return set(values) if len(values) == len(set(values)) else None


_ITEMS = re.compile(r"\(([a-z][a-z0-9_]*(?:,\s*[a-z][a-z0-9_]*)+)\)")
_TAG = re.compile(r"\bexactly one ([a-z]+) tag\b", re.IGNORECASE)


def _tag_contract(registry, resources):
    """Derive a canonical read port before the behavior model names any state."""
    rule = registry.get("binding_requirement", "")
    rid = registry.get("source_requirement_id")
    identifier = registry.get("identifier", "")
    domain = _domain(rule)
    tags = _TAG.findall(rule)
    if (not rid or not re.fullmatch(r"[a-z][a-z0-9_]*", identifier) or len(tags) != 1
            or not domain or not 2 <= len(domain) <= 128 or _UNSAFE.search(rule)
            or not re.search(r"\bread[- ]only\b", rule, re.IGNORECASE)
            or "item identifier" not in rule.lower()):
        return None
    tag = tags[0].lower()
    candidates = []
    for resource in resources:
        if resource.get("source_requirement_id") != rid:
            continue
        purpose = resource.get("purpose", "")
        for sentence in re.split(r"(?<=[.!?])\s+", purpose):
            if (_UNSAFE.search(sentence) or "mod initialization" not in sentence.lower()
                    or not re.search(r"\bregister(?:s|ed|ing)?\b", sentence, re.IGNORECASE)
                    or not re.search(rf"\b{tag} (?:enum|tag)\b", sentence, re.IGNORECASE)):
                continue
            for group in _ITEMS.findall(sentence):
                items = [item.strip() for item in group.split(",")]
                if len(items) != len(domain) or len(set(items)) != len(domain):
                    continue
                links = {}
                for item in items:
                    choices = domain.intersection(item.upper().split("_"))
                    if len(choices) == 1:
                        links[item] = choices.pop()
                if set(links.values()) == domain:
                    candidates.append((resource, links))
    if len(candidates) != 1:
        return None
    resource, links = candidates[0]
    # Names can corroborate a unique mapping, never override an explicit
    # per-item exception or an independently specified association.
    for item in links:
        if (re.search(rf"\b{item}\b", rule, re.IGNORECASE)
                or len(re.findall(rf"\b{item}\b", resource["purpose"], re.IGNORECASE)) != 1):
            return None
    return {"source_name": f"{identifier}_{tag}_by_item", "source_requirement_id": rid,
            "tag": tag, "items": links, "policy_sha256": _digest([registry, resource])}


def registered_tag_ports(spec):
    """Only advertise unambiguous read-only item indexes to the planner."""
    ports = [p for r in spec.get("registries", ()) if isinstance(r, Mapping)
             if (p := _tag_contract(r, [d for d in spec.get("data_resources", ())
                                        if isinstance(d, Mapping)]))]
    return [p for p in ports if sum(q["source_name"] == p["source_name"] for q in ports) == 1]


def _owned_contract(name, rid, records, writers):
    data = _records(records, rid, "data_resources")
    regs = _records(records, rid, "registries")
    ports = registered_tag_ports({"registries": regs, "data_resources": data})
    direct = [p for p in ports if p["source_name"] == name]
    if direct:
        return direct[0] if not writers else None
    # Legacy proposals used a prose label and a separate initialization
    # behavior. Neither is authority unless both prove the same contract.
    match = _BINDINGS.search(name)
    if not match or len(writers) != 1:
        return None
    writer = writers[0]
    trigger, effects = writer.get("trigger", ""), writer.get("effects", "")
    items = [item.strip() for item in match["items"].split(",")]
    tag = match["tag"]
    if (not re.fullmatch(r"(?:the )?(?:server-side )?mod initializer runs at mod initialization"
                         r"(?: on the server[^.;]*)?\.?", trigger, re.IGNORECASE)
            or f"each tagged with a {tag} enum value" not in effects
            or _UNSAFE.search(trigger + " " + effects.split(".")[0])
            or len(items) != len(set(items))
            or not any(set(re.split(r",\s*", group)) == set(items) for group in _ITEMS.findall(effects))):
        return None
    matches = [p for p in ports if p["tag"] == tag and set(p["items"]) == set(items)
               and set(p["items"].values()) == _domain(effects)
               and p["source_name"].removesuffix(f"_{tag}_by_item").replace("_", " ") in name[:match.start()]]
    if len(matches) != 1:
        return None
    return {**matches[0], "writer": writer["behavior_id"], "writer_sha256": _digest(writer)}


def try_registered_tags(*, graph, behavior, source_records, materialized_prerequisite_api):
    """Require independent agreement of writer, registry, resource and real registration keys."""
    name = graph.get("source_name") or ""
    binding = graph.get("binding") or {}
    rid = graph.get("source_requirement_id")
    if (not rid or not isinstance(behavior, Mapping)
            or behavior.get("requirement_id") != rid or not graph.get("original_source_quote")
            or graph.get("required_java_type") not in (None, "java.util.Map")
            or binding.get("binding") != "world_state" or binding.get("verified_symbol_ref") is not None
            or binding.get("original_name") != name or _UNSAFE.search(name)
            or name not in behavior.get("runtime_state_reads", ())
            or name in behavior.get("runtime_state_writes", ())):
        return None
    writers = [row for row in behavior.get("_source_policy_behaviors", ())
               if row.get("requirement_id") == rid and name in row.get("runtime_state_writes", ())]
    contract = _owned_contract(name, rid, source_records, writers)
    if not contract:
        return None
    items = contract["items"]
    keys = registered_identifiers(materialized_prerequisite_api)
    fields = _fields(materialized_prerequisite_api)
    members, entries = [], []
    for item in sorted(items):
        matches = [f for f in fields if f["type"] == "net.minecraft.world.item.Item"
                   and f["name"] == item.upper()]
        if len(matches) != 1:
            return None
        field = matches[0]
        key = keys.get((field["ref"], field["source_hash"]))
        if not isinstance(key, str) or not re.fullmatch(r"[a-z0-9_.-]+:" + re.escape(item), key):
            return None
        label = items[item]
        members.append({**field, "identifier": key, "tag": label})
        entries.append(f'java.util.Map.entry({field["owner"]}.{field["name"]}, {json.dumps(label)})')
    if (len({f["owner"] for f in members}) != 1
            or len({f["identifier"].split(":")[0] for f in members}) != 1):
        return None
    return {"java_type": "java.util.Map", "expression": "java.util.Map.ofEntries(" + ", ".join(entries) + ")",
            "provenance": "host_authored_checked_source_unverified", "runtime_verified": False,
            "source_symbol_refs": sorted(f["ref"] for f in members),
            "registered_tag_projection": {"members": members, "contract": contract,
                                          "source_sha256": _digest(graph["original_source_quote"])}}
