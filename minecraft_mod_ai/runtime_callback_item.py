"""Resolve a held item identity from the actual interaction hand.

A domain-specific item name is not a JVM method name. Its occurrence must
identify the held operand before the host can bind the inspected hand read.
The registry lookup is a typed platform operation, not a generated item ID.
"""
from __future__ import annotations

import re

from .host_rule_provenance import observation_words

_PLAYER = "net.minecraft.world.entity.player.Player"
_HAND = "net.minecraft.world.InteractionHand"
_STACK = "net.minecraft.world.item.ItemStack"
_ITEM = "net.minecraft.world.item.Item"
_REGISTRIES = "net.minecraft.core.registries.BuiltInRegistries"
_IDS = {"net.minecraft.resources.Identifier", "net.minecraft.resources.ResourceLocation"}
_ID_WORDS = {"id", "identifier"}
_HELD = re.compile(r"\b(?:hold|holds|holding|held)\s+([^,.;!?\n]+)", re.IGNORECASE)
_QUALIFIERS = {"item", "stack", "held", "holding", "by", "player", "hand", "in", "id", "identifier"}


def interaction_held_item_id(behavior, name, callback_params, symbols, required_type, planner=None):
    """Compile only an explicit held-item-ID observation on a real callback."""
    from .host_rule_source_plan import RuntimeSourcePlanner

    words = observation_words(name)
    if (not words & _ID_WORDS or not words & {"held", "holding"}
            or "item" not in words or required_type not in (None, "java.lang.String")
            or name in (behavior.get("runtime_state_writes") or ())
            or words & {"mainhand", "offhand", "main", "off", "selected", "slot"}):
        return None
    domain = words - _QUALIFIERS
    trigger = str(behavior.get("trigger") or "")
    operands = []
    for match in _HELD.finditer(trigger):
        phrase = re.split(r"\b(?:whose|which|that|when|while|if|unless|until|by)\b",
                          match[1], maxsplit=1, flags=re.IGNORECASE)[0]
        if re.search(r"\b(?:and|or)\b", phrase, flags=re.IGNORECASE):
            return None
        operand = observation_words(phrase)
        if operand & {"main", "off", "mainhand", "offhand"}:
            return None
        operands.append(operand - _QUALIFIERS)
    # One occurrence, one held operand. Do not infer an inventory selection,
    # a second held object, or a main/offhand default from a generic name.
    if len(operands) != 1 or not domain <= operands[0]:
        return None
    if not isinstance(planner, RuntimeSourcePlanner) or planner.symbols is not symbols:
        planner = RuntimeSourcePlanner(symbols)
    params = list(callback_params)
    if len({p["name"] for p in params}) != len(params):
        return None
    players = [i for i, p in enumerate(params) if _PLAYER in planner.ancestors(p["type"])]
    hands = [i for i, p in enumerate(params) if p["type"] == _HAND]
    if len(players) != 1 or len(hands) != 1:
        return None

    def method(receiver, method_name, result_types, parameter_lists):
        ancestors = planner.ancestors(receiver)
        options = [(ref, row) for owner in ancestors
                   for ref, row in (*planner.members.get(owner, ()),
                                    *planner.argument_reads.get(owner, ()))
                   if row.get("kind") == "METHOD" and row.get("name") == method_name
                   and row.get("return_type") in result_types
                   and tuple(row.get("parameters") or ()) in parameter_lists
                   and int(row.get("access") or 0) & 9 == 1 and not row.get("throws")]
        own = [row for row in options if row[1]["owner"] == receiver]
        options = own or options
        return options[0] if len(options) == 1 else None

    player = params[players[0]]
    hand = params[hands[0]]
    if not all(re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", p["name"]) for p in (player, hand)):
        return None
    read_hand = method(player["type"], "getItemInHand", {_STACK}, {(_HAND,)})
    read_item = method(_STACK, "getItem", {_ITEM}, {()})
    fields = [(ref, row) for ref, row in symbols.items()
              if row.get("owner") == _REGISTRIES and row.get("kind") == "FIELD"
              and row.get("name") == "ITEM" and int(row.get("access") or 0) & 0x19 == 0x19]
    if not read_hand or not read_item or len(fields) != 1:
        return None
    registry_ref, registry = fields[0]
    registry_type = registry.get("return_type")
    if not isinstance(registry_type, str):
        return None
    read_key = method(registry_type, "getKey", _IDS, {(_ITEM,), ("java.lang.Object",)})
    if not read_key:
        return None
    expression = (f"{_REGISTRIES}.ITEM.getKey("
                  f"{player['name']}.getItemInHand({hand['name']}).getItem()).toString()")
    return {
        "java_type": "java.lang.String", "expression": expression,
        "source_symbol_refs": [read_hand[0], read_item[0], registry_ref, read_key[0]],
        "provenance": "host_composed_inspected_source_unverified",
        "key_types": {}, "item_types": [], "runtime_verified": False,
    }
