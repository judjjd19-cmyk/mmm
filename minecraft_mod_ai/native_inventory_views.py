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
    if not _native_observation(name, runtime_bindings):
        return name
    if name in SNAPSHOTS or re.fullmatch(
            r"player(?:'s)?\s+inventory\s+(?:item\s+)?stack\s+contents"
            r"(?:\s*\(native observation of [^()\r\n]+\))?",
            name, re.I):
        return "player.inventory"
    return name


def _native_observation(name, bindings):
    entry = bindings.get(name)
    return (isinstance(entry, dict) and entry.get("binding") == "world_state"
            and entry.get("original_name") == name and entry.get("observation") == name
            and entry.get("semantic_status") == "host_native_runtime_owner")


def _consumed_collection(row, name, bindings):
    """Bind the direct object of a transfer, never an inventory prefix alone."""
    match = re.fullmatch(r"player[._]inventory[._]([a-z]+(?:_[a-z]+)*s)", name)
    if not match or not _native_observation(name, bindings):
        return False
    noun = match[1].replace("_", " ")
    # Require the exact affirmative item operand and its physical source.
    # "checks crops", "deducts coins" or "changes crop permissions" do not bind.
    transfer = (r"\b(?:deducts|consumes|removes)\s+(?:(?:the|matched|selected|required)\s+)*"
                + re.escape(noun) + r"\s+from\s+(?:the\s+)?(?:player(?:'s)?\s+)?inventory\b")
    clauses = re.split(r"[,.;:\n]+", row.get("effects") or "")
    return any(re.match(r"^\s*(?:(?:the )?server |then |and )?" + transfer, clause, re.I)
               for clause in clauses)


def _owned_write(row, bindings, name, reads, allow_consumed):
    if inventory_write_port(name, bindings) == "player.inventory":
        return name not in SNAPSHOTS or name in reads
    return allow_consumed and name in reads and _consumed_collection(row, name, bindings)


def inventory_writes(row, bindings, *, allow_consumed=True):
    """Only a bound read/modify/write view may represent a snapshot update."""
    reads = set(row.get("runtime_state_reads") or ())
    return frozenset(name for name in row.get("runtime_state_writes") or ()
                     if _owned_write(row, bindings, name, reads, allow_consumed))


def materialized_writes(row, bindings, effects, operations):
    inventory = inventory_writes(row, bindings, allow_consumed="consume_inventory" in operations)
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


def physical_inventory_paths(name, bindings, paths):
    """Do not let an ender chest or a menu supply an ordinary inventory transfer."""
    if name not in INVENTORY_WRITE_NAMES or not _native_observation(name, bindings):
        return paths
    return [path for path in paths if path.get("return_type") in {
        "net.minecraft.world.entity.player.Inventory", "net.minecraft.entity.player.PlayerInventory"}]
