"""Runtime-data provenance gate shared by planner and producer compilation.

A typed value is not evidence of its *meaning*. In particular, a source name
that does not happen to match a built-in Minecraft state name cannot be
presumed immutable just because the planning model omitted its write.
New immutable design data may be authored for a source record whose exact
name or same-requirement original purpose independently identifies the named
read-only value. Mere same-feature resource ownership does not authorize it.
Otherwise runtime producer work remains unresolved.
"""
from __future__ import annotations
from collections.abc import Mapping, Sequence


def explicitly_owned_design_data(
    behavior: Mapping, source_name: str, binding: Mapping | None,
    source_records: Sequence[Mapping],
) -> bool:
    if (not isinstance(behavior, Mapping) or not isinstance(source_name, str)
            or not source_name or source_name in
            (behavior.get("runtime_state_writes") or ())):
        return False
    owner = behavior.get("requirement_id")
    quote = behavior.get("source_quote")
    if (not isinstance(owner, str) or not owner
            or not isinstance(quote, str) or not quote.strip()):
        return False
    if (binding is not None and (
        not isinstance(binding, Mapping)
        or binding.get("binding") != "world_state"
        or binding.get("semantic_status") != "host_classified_unbound_read"
        or binding.get("original_name") != source_name
        or binding.get("verified_symbol_ref")
    )):
        return False
    from .host_rule_provenance import observation_words

    static_kinds = {
        "configuration", "registry", "mapping", "table", "schedule",
        "constant", "data", "settings", "list", "set",
    }
    # A *positive* typed resource is not enough when the very same source
    # value is the mutable target of the original behavior's effect. Model
    # omission from runtime_state_writes must not erase that dependence.
    name_words = observation_words(source_name)
    effect_words = observation_words(behavior.get("effects") or "")
    if not name_words or name_words & effect_words:
        return False

    exact = []
    inferred = []
    for entry in source_records:
        if (not isinstance(entry, Mapping)
                or not str(entry.get("record_ref") or "").startswith(
                    "resources_and_ui.data_resources[")
                or not isinstance(entry.get("record"), Mapping)):
            continue
        record = entry["record"]
        if (record.get("source_requirement_id") != owner
                or record.get("kind") not in static_kinds
                or record.get("source_value_owner") in {
                    "runtime", "world", "entity", "player", "inventory"}):
            continue
        explicit = record.get("source_value_name")
        if explicit == source_name:
            exact.append(entry)
        elif not explicit:
            # The canonical worksheet currently contains only kind, purpose
            # and owner; it cannot invent a source_value_name that was never
            # part of its accepted schema. Match a uniquely named source
            # concept in the existing original-purpose field instead. This
            # does not use the number/order of resources or a shared owner
            # as evidence; every source-name concept must actually be named.
            purpose_words = observation_words(record.get("purpose") or "")
            if name_words <= purpose_words:
                inferred.append(entry)
    # Never break a tie by model ordering or use the only resource in a
    # requirement if its purpose doesn't name the requested source.
    return len(exact) == 1 or (not exact and len(inferred) == 1)
