"""Resolve an explicitly held item from the command actor's actual hand."""
from __future__ import annotations

import re

from .host_rule_provenance import observation_words


_ACTOR = "net.minecraft.commands.CommandSourceStack"
_PLAYER = "net.minecraft.server.level.ServerPlayer"
_STACK = "net.minecraft.world.item.ItemStack"
_ITEM = "net.minecraft.world.item.Item"
_HOLD = re.compile(r"\b(?:hold|holds|holding)\s+([^,.;!?\n]+)", re.I)
_ITEM_KIND_WORDS = {"type", "kind", "item", "stack"}


def command_held_item(behavior, name, callback_params, symbols, required_type, planner):
    """Bind a named held object, including its item identity if requested."""
    from .host_rule_source_plan import RuntimeSourcePlanner

    requested_words = observation_words(name)
    domain = requested_words - _ITEM_KIND_WORDS
    if not domain or name in (behavior.get("runtime_state_writes") or ()):
        return None
    held = []
    for field in ("trigger", "source_quote"):
        for match in _HOLD.finditer(str(behavior.get(field) or "")):
            # Coordinated verbs can share their following operand. A later
            # clause or an independently named second object cannot bind it.
            operand = re.sub(r"^(?:and|or)\s+select(?:ing|s)?\s+", "", match[1], flags=re.I)
            operand = re.split(r"\b(?:whose|which|that|when|while|if|unless|until|and|or)\b",
                               operand, maxsplit=1, flags=re.I)[0]
            held.append(observation_words(operand) - _ITEM_KIND_WORDS)
    selected_slots, selected_ids = [], []
    for match in re.finditer(r"\b(?:select|selects|selecting|selected)\s+([^,.;!?\n]+)",
                             str(behavior.get("trigger") or ""), flags=re.I):
        operand = re.split(r"\b(?:whose|which|that|when|while|if|unless|until|and|or|in|from|using)\b",
                           match[1], maxsplit=1, flags=re.I)[0]
        if observation_words(operand) - _ITEM_KIND_WORDS != domain:
            continue
        for index, row in enumerate(behavior.get("_source_ui_inputs") or (), 1):
            if index >= len(callback_params):
                continue
            words = observation_words(str(row.get("name") or "") + " " + str(row.get("label") or ""))
            linked = domain <= words or bool(words & {"inventory", "item"})
            if not linked:
                continue
            parameter = callback_params[index]
            if row.get("type") == "int" and "slot" in words and parameter["type"] == "int":
                selected_slots.append(parameter["name"])
            if (row.get("type") == "string" and words & {"id", "identifier"}
                    and parameter["type"] in {"String", "java.lang.String"}):
                selected_ids.append(parameter["name"])
    selected_slots = list(dict.fromkeys(selected_slots))
    selected_ids = list(dict.fromkeys(selected_ids))
    if domain not in held and not selected_slots and not selected_ids:
        return None
    actors = [row["name"] for row in callback_params if row.get("type") == _ACTOR]
    if len(actors) != 1:
        return None
    kind = required_type or (_ITEM if requested_words & {"type", "kind"} else _STACK)
    if kind not in {_STACK, _ITEM}:
        return None
    if not isinstance(planner, RuntimeSourcePlanner) or planner.symbols is not symbols:
        planner = RuntimeSourcePlanner(symbols)

    def getter(receiver, method, result):
        refs = [ref for owner in planner.ancestors(receiver)
                for ref, row in planner.members.get(owner, ())
                if row["kind"] == "METHOD" and row["name"] == method
                and row["return_type"] == result and not row.get("parameters")]
        # Prefer the declaration on the actual receiver when it overrides a
        # compatible inherited method. Competing inherited APIs are ambiguous.
        own = [ref for ref in refs if symbols[ref]["owner"] == receiver]
        options = own or refs
        return options[0] if len(options) == 1 else None

    player = getter(_ACTOR, "getPlayer", _PLAYER)
    hand = getter(_PLAYER, "getMainHandItem", _STACK)
    empty = _STACK + "#EMPTYLnet/minecraft/world/item/ItemStack;"
    field = symbols.get(empty, {})
    if (player is None or field.get("kind") != "FIELD"
            or field.get("return_type") != _STACK or int(field.get("access") or 0) & 0x19 != 0x19):
        return None
    refs = [player, empty]
    actor = actors[0] + ".getPlayer()"
    if selected_slots or selected_ids:
        if len(selected_slots) + len(selected_ids) != 1:
            return None
        inventory_type = "net.minecraft.world.entity.player.Inventory"
        inventory = getter(_PLAYER, "getInventory", inventory_type)
        size = getter(inventory_type, "getContainerSize", "int")
        inventory_owners = planner.ancestors(inventory_type)
        gets = [ref for ref, row in symbols.items()
                if row.get("owner") in inventory_owners
                and row["kind"] == "METHOD" and row["name"] == "getItem"
                and row["return_type"] == _STACK and list(row.get("parameters") or ()) == ["int"]
                and int(row.get("access") or 0) & 9 == 1 and not row.get("throws")]
        own = [ref for ref in gets if symbols[ref]["owner"] == inventory_type]
        gets = own or gets
        if inventory is None or size is None or len(gets) != 1:
            return None
        inv = actor + ".getInventory()"
        refs.extend([inventory, size, gets[0]])
        if selected_slots:
            slot = selected_slots[0]
            expression = (f"({actor} == null || {slot} < 0 || {slot} >= {inv}.getContainerSize()"
                          f" ? {_STACK}.EMPTY : {inv}.getItem({slot}))")
        else:
            # Resolve a client-selected registry ID against items actually in
            # the authenticated player's inventory. No synthetic ItemStack
            # and no trust in the client's claim to own an item.
            selected_id = selected_ids[0]
            registry_owner = "net.minecraft.core.registries.BuiltInRegistries"
            fields = [(ref, row) for ref, row in symbols.items()
                      if row.get("owner") == registry_owner
                      and row.get("kind") == "FIELD" and row.get("name") == "ITEM"
                      and int(row.get("access") or 0) & 0x19 == 0x19]
            if len(fields) != 1:
                return None
            field_ref, registry = fields[0]
            registry_owners = planner.ancestors(registry["return_type"])
            key_refs = [ref for ref, row in symbols.items()
                        if row.get("owner") in registry_owners
                        and row.get("kind") == "METHOD" and row.get("name") == "getKey"
                        and row.get("return_type") in {"net.minecraft.resources.Identifier",
                                                      "net.minecraft.resources.ResourceLocation"}
                        and list(row.get("parameters") or ()) in [[_ITEM], ["java.lang.Object"]]
                        and int(row.get("access") or 0) & 9 == 1 and not row.get("throws")]
            own = [ref for ref in key_refs if symbols[ref]["owner"] == registry["return_type"]]
            key_refs = own or key_refs
            item_read = getter(_STACK, "getItem", _ITEM)
            empty_check = getter(_STACK, "isEmpty", "boolean")
            if len(key_refs) != 1 or item_read is None or empty_check is None:
                return None
            refs.extend([field_ref, key_refs[0], item_read, empty_check])
            local = "__mmmSelectedStack"
            while local in {p["name"] for p in callback_params}:
                local += "_"
            expression = (
                f"({actor} == null || {selected_id} == null || {selected_id}.isBlank()"
                f" ? {_STACK}.EMPTY : java.util.stream.IntStream.range(0, {inv}.getContainerSize())"
                f".mapToObj({inv}::getItem).filter({local} -> !{local}.isEmpty() && "
                f"java.lang.String.valueOf({registry_owner}.ITEM.getKey({local}.getItem())).equals({selected_id}))"
                f".findFirst().orElse({_STACK}.EMPTY))")
    else:
        if hand is None:
            return None
        refs.append(hand)
        expression = f"({actor} == null ? {_STACK}.EMPTY : {actor}.getMainHandItem())"
    if kind == _ITEM:
        item = getter(_STACK, "getItem", _ITEM)
        if item is None:
            return None
        if item not in refs:
            refs.append(item)
        expression += ".getItem()"
    return {
        "java_type": kind, "expression": expression, "source_symbol_refs": refs,
        "provenance": "host_composed_inspected_source_unverified",
        "key_types": {}, "item_types": [], "runtime_verified": False,
    }
