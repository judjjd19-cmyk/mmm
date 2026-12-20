"""One physical inventory, distinct read views and transaction-owned writes."""
from __future__ import annotations

import re

INVENTORY_WRITE_NAMES = frozenset({"player.inventory", "player_inventory"})

# A whole-inventory view has the same physical owner for reads and writes.
SLOT_FIELDS = frozenset(("inventory", *suffix) for suffix in (
    ("items",), ("slots",), ("stacks",), ("item", "stacks"),
    ("contents",), ("snapshot",), ("stack", "contents"), ("item", "stack", "contents"),
))


def inventory_write_port(name, runtime_bindings):
    """Resolve physical identity once for transaction planning and observation."""
    if name in INVENTORY_WRITE_NAMES:
        return "player.inventory"
    if not _native_observation(name, runtime_bindings):
        return name
    from .scoped_behavior_identity import field_parts
    label = re.sub(r"\s*\(native observation of [^()\r\n]+\)$", "", name, flags=re.I)
    parts = field_parts(label.replace("'s ", " "))
    if parts[:1] == ("player",) and parts[1:] in SLOT_FIELDS:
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


def _ports(row, key):
    return frozenset(row.get(key) or ())


def inventory_writes(row, bindings, *, allow_consumed=True):
    """Resolve full collection views without reparsing the authored effect.

    Filtered product collections still need their own operand evidence.
    """
    reads = _ports(row, "runtime_state_reads")
    writes = _ports(row, "runtime_state_writes")
    aliases = (writes & reads) - INVENTORY_WRITE_NAMES
    return (writes & INVENTORY_WRITE_NAMES) | {
        name for name in aliases if inventory_write_port(name, bindings) == "player.inventory"
        or (allow_consumed and _consumed_collection(row, name, bindings))}


def materialized_writes(row, bindings, effects, operations):
    inventory = inventory_writes(row, bindings, allow_consumed="consume_inventory" in operations)
    writes = _ports(row, "runtime_state_writes") - inventory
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
    reads = _ports(behavior, "runtime_state_reads")
    if name in _ports(behavior, "runtime_state_writes"):
        return name in reads and name in inventory_writes(behavior, {name: binding})
    return contents or (name in reads
                        and inventory_write_port(name, {name: binding}) == "player.inventory")


def physical_inventory_paths(name, bindings, paths):
    """Do not let an ender chest or a menu supply an ordinary inventory transfer."""
    if name not in INVENTORY_WRITE_NAMES or not _native_observation(name, bindings):
        return paths
    return [path for path in paths if path.get("return_type") in {
        "net.minecraft.world.entity.player.Inventory", "net.minecraft.entity.player.PlayerInventory"}]
