"""Resolve a finite, initialization-owned tag index over registered Java items."""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping

_BINDINGS = re.compile(
    r"\b(?P<tag>[a-z]+) tag bindings \((?P<items>[a-z0-9_, ]+)\) registered at mod initialization\.?$")
_ENUM = re.compile(r"\(([A-Z][A-Z0-9_]*(?:,\s*[A-Z][A-Z0-9_]*)+)\)")
_UNSAFE = re.compile(r"\b(?:not|never|except|unless|mutable|overwrite\w*|reassign\w*|reload\w*)\b", re.IGNORECASE)


def _digest(record):
    payload = json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode()).hexdigest()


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


def _unique_item_tags(group, domain):
    items = [item.strip() for item in group.split(",")]
    if len(items) != len(domain) or len(set(items)) != len(domain):
        return None
    links = {}
    for item in items:
        choices = domain.intersection(item.upper().split("_"))
        if len(choices) == 1:
            links[item] = choices.pop()
    return links if set(links.values()) == domain else None


def _resource_candidates(resources, rid, tag, domain):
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
                links = _unique_item_tags(group, domain)
                if links:
                    candidates.append((resource, links))
    return candidates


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
    candidates = _resource_candidates(resources, rid, tag, domain)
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
    return _legacy_contract(name, ports, writers)


def _legacy_contract(name, ports, writers):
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
    return _matching_writer(ports, match, name, tag, items, effects, writer)


def _matching_writer(ports, match, name, tag, items, effects, writer):
    matches = [p for p in ports if p["tag"] == tag and set(p["items"]) == set(items)
               and set(p["items"].values()) == _domain(effects)
               and p["source_name"].removesuffix(f"_{tag}_by_item").replace("_", " ") in name[:match.start()]]
    if len(matches) != 1:
        return None
    return {**matches[0], "writer": writer["behavior_id"], "writer_sha256": _digest(writer)}


def registered_tag_contract(graph, behavior, source_records):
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
    return _reader_contract(behavior, name, rid, source_records)


def _reader_contract(behavior, name, rid, source_records):
    writers = [row for row in behavior.get("_source_policy_behaviors", ())
               if row.get("requirement_id") == rid and name in row.get("runtime_state_writes", ())]
    return _owned_contract(name, rid, source_records, writers)


def is_immutable_input(plan):
    return plan.get("registered_tag_projection") is not None or plan.get("provenance") in {
        "model_authored_configuration_unverified", "bound_canonical_source_value_unverified",
        "host_authored_design_data_unverified",
    }
