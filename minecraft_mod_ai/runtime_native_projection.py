"""Typed projections of actual native callback operands.

The host composes a finite, inspected JVM recipe for a known observation.
A model label alone cannot create a native receiver, a registry ID, or a
default block/hand. These producers are read-only and require javac and
gameplay validation like every other source plan.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping

from .host_rule_provenance import observation_words
from .java_operation_ir import parameter_types

_PLAYER = "net.minecraft.world.entity.player.Player"
_SERVER_PLAYER = "net.minecraft.server.level.ServerPlayer"
_COMMAND_SOURCE = "net.minecraft.commands.CommandSourceStack"
_INVENTORY = "net.minecraft.world.entity.player.Inventory"
_LEVEL = "net.minecraft.world.level.Level"
_HIT = "net.minecraft.world.phys.BlockHitResult"
_POS = "net.minecraft.core.BlockPos"
_STATE = "net.minecraft.world.level.block.state.BlockState"
_BLOCK = "net.minecraft.world.level.block.Block"
_BLOCKS = "net.minecraft.world.level.block.Blocks"
_KEY = "net.minecraft.resources.ResourceKey"
_STACK = "net.minecraft.world.item.ItemStack"
_ITEM = "net.minecraft.world.item.Item"
_REGISTRIES = "net.minecraft.core.registries.BuiltInRegistries"
_IDS = {"net.minecraft.resources.Identifier", "net.minecraft.resources.ResourceLocation"}
_ID = re.compile(r"[a-z0-9_.-]+:[a-z0-9_./-]+")
_JAVA_IDENT = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
# Roles describe the projection, not a particular sentence or game feature.
_TARGET_ROLES = {"target", "targeted", "clicked", "selected"}
_POSITION_ROLES = {"tile", "block", "position", "coordinate", "coordinates"}
_ID_ROLES = {"id", "identifier", "identity", "key"}
_PREDICATE_ROLES = {"whether", "predicate", "matches", "flag", "test", "check", "is"}
_PROJECTION_WORDS = (_TARGET_ROLES | _POSITION_ROLES | _ID_ROLES | _PREDICATE_ROLES
                     | {"it", "its", "type", "at", "with", "for", "that"})
# Platform vocabulary, not an authored game's identifier. All selected
# constants must actually occur in the target version's Blocks ABI.
_VANILLA_BLOCK_TERMS = {"tilled soil": "farmland"}
_METHOD_NAMES = {
    "getBlockPos", "getBlockState", "getBlock", "dimension", "identifier",
    "location", "asLong", "getInventory", "getContainerSize", "getItem",
    "getKey", "getCount", "isEmpty", "getPlayer", "copy", "getOnPos", "onGround",
    "getLevel", "level", "getItemInHand",
}


class _NativeProjectionAbi:
    def __init__(self, params, symbols, planner=None):
        from .host_rule_source_plan import RuntimeSourcePlanner
        self.planner = (planner if isinstance(planner, RuntimeSourcePlanner)
                        and planner.symbols is symbols else RuntimeSourcePlanner(symbols))
        self.params = [p for p in params if isinstance(p, Mapping)
                       and isinstance(p.get("type"), str)
                       and isinstance(p.get("name"), str)
                       and _JAVA_IDENT.fullmatch(p["name"])]
        self.valid = len(self.params) == len(params) and len({
            p["name"] for p in self.params}) == len(params)
        self.refs = []
        # Build the small typed platform index at most once per inspected ABI.
        index = getattr(self.planner, "_mmm_native_projection_index", None)
        if index is None:
            index = {}
            for ref, row in symbols.items():
                if (row.get("kind") == "METHOD" and row.get("name") in _METHOD_NAMES
                        or row.get("kind") == "FIELD"
                        and row.get("owner") in {_BLOCKS, _REGISTRIES, _INVENTORY, "net.minecraft.world.InteractionHand"}):
                    index.setdefault((row.get("owner"), row.get("name")), []).append((ref, row))
            self.planner._mmm_native_projection_index = index
        self.index = index

    def receiver(self, owner):
        if not self.valid:
            return None
        rows = [p for p in self.params if owner in self.planner.ancestors(p["type"])]
        return rows[0] if len(rows) == 1 else None

    def method(self, receiver, name, returns, args=()):
        options = [(ref, row) for owner in self.planner.ancestors(receiver)
                   for ref, row in self.index.get((owner, name), ())
                   if row.get("kind") == "METHOD"
                   and int(row.get("access") or 0) & 9 == 1
                   and not row.get("static") and not row.get("throws")
                   and row.get("return_type") in returns
                   and tuple(parameter_types(row)) == tuple(args)]
        # A more-specific overriding declaration is authoritative. Two
        # incomparable owners or same-owner overloads remain ambiguous.
        options = [(ref, row) for ref, row in options
                   if not any(other["owner"] != row["owner"]
                              and row["owner"] in self.planner.ancestors(other["owner"])
                              for _, other in options)]
        if len(options) != 1:
            return None
        ref, row = options[0]
        self.refs.append(str(ref))
        return row

    def field(self, owner, name, returns=None):
        rows = [(ref, row) for ref, row in self.index.get((owner, name), ())
                if row.get("kind") == "FIELD"
                and int(row.get("access") or 0) & 0x19 == 0x19
                and isinstance(row.get("return_type"), str)
                and (returns is None or row["return_type"] in returns)]
        if len(rows) != 1:
            return None
        ref, row = rows[0]
        self.refs.append(str(ref))
        return row

    def plan(self, expression, keys, item_types, **fields):
        return {
            "java_type": "java.util.Map", "expression": expression,
            "source_symbol_refs": list(dict.fromkeys(self.refs)),
            "provenance": "host_composed_inspected_source_unverified",
            "key_types": keys, "item_types": item_types,
            "runtime_verified": False, **fields,
        }


def target_tile_snapshot(behavior, name, params, symbols, required_type, planner=None):
    """Read the actual clicked world position and a checked native block test."""
    if (required_type not in (None, "java.util.Map")
            or name in (behavior.get("runtime_state_writes") or ())):
        return None
    # Discover the complete projection from atomic roles and an inspected
    # native constant. No magic source sentence, user feature name or
    # prompt-specific item is an implementation contract.
    words = observation_words(name)
    raw_words = set(re.findall(r"[a-z0-9]+", name.casefold()))
    if not (words & _TARGET_ROLES and words & _POSITION_ROLES
            and words & _ID_ROLES and (words | raw_words) & _PREDICATE_ROLES):
        return None
    wanted = words - _PROJECTION_WORDS
    if not wanted:
        return None
    trigger = observation_words(behavior.get("trigger", ""))
    abi = _NativeProjectionAbi(params, symbols, planner)
    matches = set()
    for (owner, field), rows in abi.index.items():
        if owner != _BLOCKS or not isinstance(field, str) or not _JAVA_IDENT.fullmatch(field):
            continue
        if not any(row.get("kind") == "FIELD" and row.get("return_type") == _BLOCK
                   for _, row in rows):
            continue
        platform_name = field.casefold().replace("_", " ")
        terms = [platform_name, *(alias for alias, target in _VANILLA_BLOCK_TERMS.items()
                                  if target == platform_name)]
        for noun in terms:
            domain = observation_words(noun) - _POSITION_ROLES
            if domain == wanted and (domain <= trigger
                                     or observation_words(platform_name) <= trigger):
                matches.add((field, noun))
    if len(matches) != 1:
        return None
    field, noun = next(iter(matches))
    level, hit = abi.receiver(_LEVEL), abi.receiver(_HIT)
    if level is None or hit is None:
        return None
    if not (abi.method(hit["type"], "getBlockPos", {_POS})
            and abi.method(level["type"], "getBlockState", {_STATE}, (_POS,))
            and abi.method(_STATE, "getBlock", {_BLOCK})
            and abi.method(_POS, "asLong", {"long"})
            and abi.method(level["type"], "dimension", {_KEY})
            and abi.field(_BLOCKS, field, {_BLOCK})):
        return None
    identifier = abi.method(_KEY, "identifier", _IDS)
    if identifier is None:
        identifier = abi.method(_KEY, "location", _IDS)
    if identifier is None:
        return None
    pos = f"{hit['name']}.getBlockPos()"
    dimension = f"{level['name']}.dimension().{identifier['name']}().toString()"
    block = f"{level['name']}.getBlockState({pos}).getBlock()"
    predicate_key = "is_" + noun.replace(" ", "_")
    identity_key = "tile_id" if "tile" in words else "block_id"
    expression = (
        f'java.util.Map.of("{identity_key}", {dimension} + ":" + {pos}.asLong(), '
        f'"{predicate_key}", {block} == {_BLOCKS}.{field})')
    return abi.plan(expression, {identity_key: "java.lang.String", predicate_key: "boolean"},
                    [], native_projection="clicked_dimension_position_and_block")


def _recipe_ingredient_ids(behavior, records):
    from .runtime_data_record_views import conversion_table_from_record
    owner = behavior.get("requirement_id")
    candidates = [entry for entry in records if isinstance(entry, Mapping)
                  and str(entry.get("record_ref", "")).startswith("resources_and_ui.data_resources[")
                  and isinstance(entry.get("record"), Mapping)
                  and entry["record"].get("source_requirement_id") == owner
                  and isinstance(entry["record"].get("runtime_conversion_table"), Mapping)]
    if len(candidates) != 1:
        return None
    row = candidates[0]
    table = conversion_table_from_record(row["record"])
    if table is None:
        return None
    items = sorted({item for recipe in table.values() for item in recipe["ingredients"]})
    if not items or len(items) > 256 or not all(_ID.fullmatch(item) for item in items):
        return None
    return row["record_ref"], items


def inventory_ingredient_snapshot(behavior, name, params, symbols, records, required_type, planner=None):
    """Count actual stack quantities for the approved recipe ingredient set.

    This is the aggregate inventory-count input to recipe matching, not a
    detached list of invented ItemStacks. Include zero for absent items and
    never use client-provided quantities or mutate the inventory.
    """
    words = observation_words(name)
    required = {"player", "inventory", "snapshot"}
    if (not required <= words or not words & {"count", "counts"}
            or not words & {"stack", "stacks", "item", "items"}
            or required_type not in (None, "java.util.Map")
            or name in (behavior.get("runtime_state_writes") or ())
            or words & {"nbt", "component", "components", "durability", "slot", "slots"}):
        return None
    effect = observation_words(str(behavior.get("effects", "")) + " " + str(behavior.get("intent", "")))
    if not effect & {"recipe", "recipes"} or "inventory" not in effect:
        return None
    source = _recipe_ingredient_ids(behavior, records)
    if source is None:
        return None
    record_ref, ids = source
    abi = _NativeProjectionAbi(params, symbols, planner)
    player = abi.receiver(_PLAYER)
    if player is None:
        return None
    if not (abi.method(player["type"], "getInventory", {_INVENTORY})
            and abi.method(_INVENTORY, "getContainerSize", {"int"})
            and abi.method(_INVENTORY, "getItem", {_STACK}, ("int",))
            and abi.method(_STACK, "getItem", {_ITEM})
            and abi.method(_STACK, "getCount", {"int"})
            and abi.method(_STACK, "isEmpty", {"boolean"})):
        return None
    registry = abi.field(_REGISTRIES, "ITEM")
    if registry is None:
        return None
    getter = (abi.method(registry["return_type"], "getKey", _IDS, (_ITEM,))
              or abi.method(registry["return_type"], "getKey", _IDS, ("java.lang.Object",)))
    if getter is None:
        return None
    occupied = {p["name"] for p in abi.params}
    names = []
    for base in ("__mmmIngredient", "__mmmInventorySlot", "__mmmInventoryStack"):
        while base in occupied:
            base += "_"
        names.append(base)
        occupied.add(base)
    ingredient, slot, stack = names
    inv = f"{player['name']}.getInventory()"
    constants = ", ".join(json.dumps(item) for item in ids)
    expression = (
        f"java.util.stream.Stream.of({constants}).collect("
        "java.util.stream.Collectors.toUnmodifiableMap(java.util.function.Function.identity(), "
        f"{ingredient} -> java.util.stream.IntStream.range(0, {inv}.getContainerSize())"
        f".mapToObj({slot} -> {inv}.getItem({slot}))"
        f".filter({stack} -> !{stack}.isEmpty() && {ingredient}.equals("
        f"{_REGISTRIES}.ITEM.getKey({stack}.getItem()).toString()))"
        f".mapToLong({stack} -> {stack}.getCount()).sum()))")
    return abi.plan(expression, {item: "long" for item in ids}, ["long"],
                    native_projection="actual_inventory_recipe_ingredient_counts",
                    ingredient_source_record_ref=record_ref,
                    ingredient_ids_sha256=hashlib.sha256(json.dumps(
                        ids, separators=(",", ":")).encode()).hexdigest())


def _inventory_limit(abi, inv, behavior, name):
    if name not in (behavior.get("runtime_state_writes") or ()):
        return inv + ".getContainerSize()"
    # Ingredient staging consumes only ordinary inventory slots. Never count
    # armor or offhand as available inputs for this read/modify/write view.
    if abi.field(_INVENTORY, "INVENTORY_SIZE", {"int"}) is None:
        return None
    return _INVENTORY + ".INVENTORY_SIZE"


def _matches_item_name(name, phrase):
    # Qualified identifiers may repeat words from the declaring system.
    owner, field = name.rsplit(".", 1)
    wanted = phrase.lower().split()
    if len(wanted) < 2:
        return False
    domain = observation_words(owner)
    for word in field.split("_"):
        if wanted and word == wanted[0]:
            wanted.pop(0)
        elif word not in domain:
            return False
    return not wanted


def _held_item_operand(behavior, name):
    # A logical system prefix identifies the owner, not part of the item name.
    if not re.fullmatch(r"[A-Za-z_]\w*\.[a-z][a-z_0-9]*_item", name):
        return False
    trigger = behavior.get("trigger") or ""
    holds = re.findall(r"\b(?:holding|holds)\s+(?:an? |the )?(?:valid )?([\w ]+? item)\b", trigger, re.I)
    return (len(holds) == 1 and _matches_item_name(name, holds[0])
            and name in (behavior.get("runtime_state_reads") or ())
            and name not in (behavior.get("runtime_state_writes") or ()))


def _held_item(abi, required_type):
    if required_type not in (None, _STACK) or not abi.valid:
        return None
    hands = [p["name"] for p in abi.params if p["type"] == "net.minecraft.world.InteractionHand"]
    actors = [p for p in abi.params if {_PLAYER, _SERVER_PLAYER, _COMMAND_SOURCE}
              & set(abi.planner.ancestors(p["type"]))]
    if len(actors) != 1 or len(hands) != 1:
        return None
    kind, source = actors[0]["type"], actors[0]["name"]
    guard = f"{source} == null || {hands[0]} == null"
    if kind == _COMMAND_SOURCE:
        if not abi.method(kind, "getPlayer", {_SERVER_PLAYER}):
            return None
        source, kind = source + ".getPlayer()", _SERVER_PLAYER
        guard += f" || {source} == null"
    if not (abi.method(kind, "getItemInHand", {_STACK}, ("net.minecraft.world.InteractionHand",))
            and abi.method(_STACK, "copy", {_STACK})):
        return None
    expression = f"({guard} ? null : {source}.getItemInHand({hands[0]}).copy())"
    return abi.plan(expression, {}, [], java_type=_STACK, native_projection="detached_held_item")


def inventory_observation(behavior, name, params, symbols, required_type, planner=None, *, binding=None):
    if _held_item_operand(behavior, name):
        return _held_item(_NativeProjectionAbi(params, symbols, planner), required_type)
    return inventory_contents_snapshot(behavior, name, params, symbols, required_type, planner, binding=binding)


def inventory_contents_snapshot(behavior, name, params, symbols, required_type, planner=None, *, binding=None):
    """Read a complete detached slot snapshot through the real callback actor.

    Copy every actual ItemStack, including empty slots and component data.
    A command actor must resolve to its own ServerPlayer through the inspected
    API; a server console cannot impersonate a player. No count-only
    projection may erase component or slot information.
    """
    words = observation_words(name)
    allowed = {"player", "s", "interacting", "authenticated", "server",
               "inventory", "contents", "native", "observation", "full",
               "complete", "snapshot", "all", "slot", "slots", "item",
               "items", "stack", "stacks", "components", "component", "nbt",
               "data", "count", "counts"}
    from .native_inventory_views import can_read_slots
    contents = {"player", "inventory", "contents"} <= words <= allowed
    if required_type not in (None, "java.util.List") or not can_read_slots(behavior, name, binding, contents):
        return None
    abi = _NativeProjectionAbi(params, symbols, planner)
    if not abi.valid:
        return None
    direct = [row for row in abi.params if _PLAYER in abi.planner.ancestors(row["type"])]
    command = [row for row in abi.params
               if _COMMAND_SOURCE in abi.planner.ancestors(row["type"])]
    if len(direct) + len(command) != 1:
        return None
    if direct:
        actor, actor_type = direct[0]["name"], direct[0]["type"]
    else:
        source = command[0]
        player = abi.method(source["type"], "getPlayer", {_SERVER_PLAYER})
        if player is None or _PLAYER not in abi.planner.ancestors(_SERVER_PLAYER):
            return None
        actor, actor_type = source["name"] + ".getPlayer()", _SERVER_PLAYER
    if not (abi.method(actor_type, "getInventory", {_INVENTORY})
            and abi.method(_INVENTORY, "getContainerSize", {"int"})
            and abi.method(_INVENTORY, "getItem", {_STACK}, ("int",))
            and abi.method(_STACK, "copy", {_STACK})):
        return None
    local = "__mmmInventorySlot"
    while local in {row["name"] for row in abi.params}:
        local += "_"
    inv = actor + ".getInventory()"
    limit = _inventory_limit(abi, inv, behavior, name)
    if not limit:
        return None
    expression = (
        f"({actor} == null ? null : java.util.stream.IntStream.range(0, "
        f"{limit}).mapToObj({local} -> "
        f"{inv}.getItem({local}).copy()).toList())")
    return {**abi.plan(expression, {}, [_STACK],
                      native_projection="detached_player_inventory_slots"),
            "java_type": "java.util.List", "nullable_runtime_source": True}


def observed_input(behavior, name, params, symbols, records, required, planner, binding):
    """Compose a native operand only after existing exact source paths were exhausted."""
    from .runtime_callback_item import interaction_held_item_id
    from .runtime_command_item import command_held_item

    args = (behavior, name, params, symbols, required, planner)
    return (calendar_tag(behavior, name, params, symbols, records, required, planner, binding)
            or target_tile_snapshot(*args)
            or inventory_ingredient_snapshot(behavior, name, params, symbols, records, required, planner)
            or inventory_observation(*args, binding=binding)
            or interaction_held_item_id(*args)
            or command_held_item(*args))


def calendar_tag(behavior, name, params, symbols, records, required, planner, binding):
    from .runtime_calendar_read import _calendar_policy, _reads_tag
    from .runtime_registry_projection import _projection_clock, _GAME_DAY_TICKS_JAVA
    if required not in (None, "java.lang.String", "String") or not _reads_tag(behavior, name, binding):
        return None
    policy = _calendar_policy(behavior, records)
    if policy is None:
        return None
    clock = _projection_clock("day", params, symbols, planner) or _player_clock(params, symbols)
    if not clock:
        return None
    labels, days = policy
    values = ", ".join(f'"{label}"' for label in labels)
    phase = f'java.lang.Math.floorDiv({clock["expression"]}, {days}L * {_GAME_DAY_TICKS_JAVA})'
    return {
        "expression": f"java.util.List.of({values}).get(java.lang.Math.floorMod({phase}, {len(labels)}))",
        "java_type": "java.lang.String",
        "source_symbol_refs": [*clock["refs"], clock["phase_duration_ref"]],
        "provenance": "host_composed_inspected_source_unverified",
        "runtime_verified": False,
    }


def _player_clock(params, symbols):
    from .clock_owned_state import CONSTANTS, LEVEL, _read_member
    from .player_day_cadence import PLAYER
    if len(params) != 1 or params[0].get("type") != PLAYER:
        return None
    arg = params[0].get("name") or ""
    bridge = _read_member(symbols, PLAYER, "level", LEVEL)
    clock = _read_member(symbols, LEVEL, "getOverworldClockTime", "long")
    ticks = _read_member(symbols, CONSTANTS, "TICKS_PER_GAME_DAY", "int", static=True, field=True)
    if not (bridge and clock and ticks and re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", arg)):
        return None
    return {"expression": arg + ".level().getOverworldClockTime()", "refs": [bridge, clock],
            "phase_duration_ref": ticks}
