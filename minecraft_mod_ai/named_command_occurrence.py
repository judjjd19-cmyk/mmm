"""Compile an explicit player command contract into a server-side Brigadier entry."""
from __future__ import annotations

import json
import re

SCHEMA = "mmm/named-command-occurrence-v1"
# Match the entire activation, never a command mentioned in a condition/effect.
_TRIGGER = re.compile(
    r"(?i:command invocation of |(?:the )?(?:player|user) (?:issues|runs|executes|invokes) (?:the )?)"
    r"(?:(?i:command)\s*:\s*|(?:(?i:command)\s+)?/)([a-z][a-z0-9_]{0,62})"
    r"(?:(?i: with (?:an? )?(?:valid )?)([a-zA-Z_][a-zA-Z0-9_]{0,63})(?i: argument)"
    r"|\s+<([a-zA-Z_][a-zA-Z0-9_]{0,63})>)?[.]?"
)


def named_command(behavior):
    trigger = str(behavior.get("trigger") or "").strip()
    match = _TRIGGER.fullmatch(trigger)
    if not match or behavior.get("source_site_ref") or behavior.get("event_binding"):
        return None
    literal, first, second = match.groups()
    argument = first or second
    # Only the identifier ABI is unambiguous here. Other argument types and
    # physical predicates require their own binding, not a generic string.
    if argument and not argument.lower().endswith(("id", "key")):
        return None
    if trigger.lower().startswith("command invocation") and not re.search(
            r"\b(?:player|user)\b|플레이어|사용자", str(behavior.get("intent") or ""), re.IGNORECASE):
        return None
    inputs = [] if not argument else [
        {"name": argument, "label": argument, "type": "string", "max_length": 256, "choices": []}]
    return literal, {"intent": str(behavior.get("intent") or trigger), "label": literal, "inputs": inputs}


def command_activation(behavior):
    from .player_action_modality import assess_player_action_modality
    from .source_occurrence_error import SourceHookUnavailable

    quote = behavior["trigger"].strip()
    try:
        scope = assess_player_action_modality(behavior, quote)
    except SourceHookUnavailable:
        return None
    return {"request_field": "trigger", "request_quote": quote, "activation_scope": scope}


def render_registration(literal, action):
    # Internal GUI commands use encoded tokens. Public commands accept a raw
    # identifier, including the namespace separator excluded by word().
    name = json.dumps(literal)
    inputs = action["inputs"]
    before, after, extract, values = "", "", "", "java.util.Map.of()"
    if inputs:
        key = json.dumps(inputs[0]["name"])
        before = (f'.then(net.minecraft.commands.Commands.argument({key}, '
                  'com.mojang.brigadier.arguments.StringArgumentType.greedyString())')
        after = ")"
        extract = f"""
                    String value = com.mojang.brigadier.arguments.StringArgumentType.getString(context, {key});
                    if (value.length() > 256 || !value.matches("(?:[a-z0-9_.-]+:)?[A-Za-z0-9_./-]+")) return 0;"""
        values = f"java.util.Map.of({key}, value)"
    return f'''        net.fabricmc.fabric.api.command.v2.CommandRegistrationCallback.EVENT.register(
            (dispatcher, registryAccess, environment) -> {{
                if (dispatcher.getRoot().getChild({name}) != null)
                    throw new IllegalStateException("Command already registered: " + {name});
                dispatcher.register(net.minecraft.commands.Commands.literal({name})
                    {before}.executes(context -> {{
                    context.getSource().getPlayerOrException();{extract}
                    return AuthoredActions.invoke({json.dumps(action["id"])}, context.getSource(), {values});
                }}){after});
            }});'''
