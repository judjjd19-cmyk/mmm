"""Runtime-data provenance gate shared by planner and producer compilation.

A typed value is not evidence of its *meaning*. In particular, a source name
that does not happen to match a built-in Minecraft state name cannot be
presumed immutable just because the planning model omitted its write.
New immutable design data may be authored only for an explicit, named,
same-requirement, read-only source resource. Otherwise runtime producer work
must remain unresolved until a checked observation or state owner exists.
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
    # A model-authored prose description or *only* same-feature resource does
    # not prove that a particular runtime value is design configuration.
    # Require the exact named, source-owned producer, before any type/model
    # decision. Unnamed records can still be authored upstream as source work.
    matches = [
        row for row in source_records
        if isinstance(row, Mapping)
        and str(row.get("record_ref") or "").startswith(
            "resources_and_ui.data_resources[")
        and isinstance(row.get("record"), Mapping)
        and row["record"].get("source_requirement_id") == owner
        and row["record"].get("source_value_name") == source_name
    ]
    if len(matches) != 1:
        return False
    record = matches[0]["record"]
    return (
        record.get("source_value_owner") not in {
            "runtime", "world", "entity", "player", "inventory"}
        and record.get("kind") in {
            "configuration", "registry", "mapping", "table", "schedule",
            "constant", "data", "settings", "list", "set"}
    )
