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
    if domain not in held:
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
    if (player is None or hand is None or field.get("kind") != "FIELD"
            or field.get("return_type") != _STACK or int(field.get("access") or 0) & 0x19 != 0x19):
        return None
    refs = [player, hand, empty]
    actor = actors[0] + ".getPlayer()"
    expression = f"({actor} == null ? {_STACK}.EMPTY : {actor}.getMainHandItem())"
    if kind == _ITEM:
        item = getter(_STACK, "getItem", _ITEM)
        if item is None:
            return None
        refs.append(item)
        expression += ".getItem()"
    return {
        "java_type": kind, "expression": expression, "source_symbol_refs": refs,
        "provenance": "host_composed_inspected_source_unverified",
        "key_types": {}, "item_types": [], "runtime_verified": False,
    }
