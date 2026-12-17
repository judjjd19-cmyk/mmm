"""One physical inventory, distinct read views and transaction-owned writes."""
from __future__ import annotations

import re

INVENTORY_WRITE_NAMES = frozenset({"player.inventory", "player_inventory"})
SNAPSHOTS = frozenset({"player_inventory_snapshot", "player.inventory_snapshot"})


def inventory_write_port(name, runtime_bindings):
    """Normalize only a source-bound native player stack-collection alias.

    A vague inventory-related field (capacity, permissions, equipment, other
    entity inventory, etc.) is not an inventory transfer participant.
    The transaction receipt and independently bound native observation must
    both exist before this alias can borrow the physical inventory owner.
    """
    if name in INVENTORY_WRITE_NAMES:
        return "player.inventory"
    entry = runtime_bindings.get(name)
    if (not isinstance(entry, dict) or entry.get("binding") != "world_state"
            or entry.get("original_name") != name or entry.get("observation") != name
            or entry.get("semantic_status") != "host_native_runtime_owner"):
        return name
    if name in SNAPSHOTS or re.fullmatch(
            r"player(?:'s)?\s+inventory\s+(?:item\s+)?stack\s+contents"
            r"(?:\s*\(native observation of [^()\r\n]+\))?",
            name, re.I):
        return "player.inventory"
    return name


def inventory_writes(row, bindings):
    """Only a bound read/modify/write view may represent a snapshot update."""
    reads = set(row.get("runtime_state_reads") or ())
    return frozenset(name for name in row.get("runtime_state_writes") or ()
                     if (name not in SNAPSHOTS or name in reads)
                     and inventory_write_port(name, bindings) == "player.inventory")


def materialized_writes(row, bindings, effects):
    inventory = inventory_writes(row, bindings)
    writes = set(row.get("runtime_state_writes") or ()) - inventory
    if effects and "block.state" in writes:
        raise ValueError("NATIVE_CONVERSION_WORLD_PLAYER_PARTICIPANT_REQUIRED: " + row["behavior_id"])
    owned = set(effects["write_owners"]) if effects else set()
    unknown = writes - ({"block.state"} | owned)
    if unknown or owned.intersection(inventory):
        names = sorted(unknown | owned.intersection(inventory))
        raise ValueError("NATIVE_INVENTORY_UNSUPPORTED_SIDE_EFFECT: " + row["behavior_id"]
                         + " writes=" + repr(names))
    aliases = sorted(inventory - INVENTORY_WRITE_NAMES)
    return {"inventory_write_aliases": aliases} if aliases else {}


def can_read_slots(behavior, name, binding, contents):
    if name in SNAPSHOTS or name in INVENTORY_WRITE_NAMES:
        return (name in behavior.get("runtime_state_reads", ())
                and inventory_write_port(name, {name: binding}) == "player.inventory")
    if name in (behavior.get("runtime_state_writes") or ()):
        return name in inventory_writes(behavior, {name: binding})
    return contents
