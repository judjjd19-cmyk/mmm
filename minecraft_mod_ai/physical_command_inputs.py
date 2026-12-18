"""Server-only operands for a command explicitly anchored to the supporting block."""
from __future__ import annotations

import re

SCHEMA = "mmm/typed-ui-occurrence-v3-support"
_COMMAND = re.compile(
    r"^(?:the )?player (?:issues|executes|runs|uses) (?:the )?(?:registered )?"
    r"command(?:\s*:\s*|\s+/)([a-z][a-z0-9_]{1,62})\b", re.I)
_SUPPORT = re.compile(
    r"\b(?:while|and) standing (?:on|at|atop) (?:an? |the )?(?:tilled )?"
    r"([a-z]+(?: [a-z]+){0,3}?) (?:block|tile)\b", re.I)
_HAND = "net.minecraft.world.InteractionHand"
_SOURCE = "net.minecraft.commands.CommandSourceStack"
_SERVER = "net.minecraft.server.level.ServerLevel"
_PLAYER = "net.minecraft.server.level.ServerPlayer"
_POS = "net.minecraft.core.BlockPos"
_BLOCKS = "net.minecraft.world.level.block.Blocks"
_BLOCK = "net.minecraft.world.level.block.Block"
_STATE = "net.minecraft.world.level.block.state.BlockState"


def _support(behavior):
    trigger = str(behavior.get("trigger") or "").strip()
    command = _COMMAND.match(trigger)
    positions = _SUPPORT.findall(trigger)
    if (not command or len(positions) != 1 or not behavior.get("state_writes")
            or re.search(r"\b(?:another|other|remote|adjacent|nearby|facing|looking at|or|not)\b", trigger, re.I)):
        return None
    field = positions[0].upper().replace(" ", "_")
    return command[1].lower(), field


def _verify_support(abi, field):
    return (abi.method(_SOURCE, "getPlayer", {_PLAYER})
            and abi.method(_SOURCE, "getLevel", {_SERVER})
            and abi.method(_PLAYER, "level", {_SERVER})
            and abi.method(_PLAYER, "onGround", {"boolean"})
            and abi.method(_PLAYER, "getOnPos", {_POS})
            and abi.method(_SERVER, "getBlockState", {_STATE}, (_POS,))
            and abi.method(_STATE, "getBlock", {_BLOCK})
            and abi.field(_BLOCKS, field, {_BLOCK}))


def command_operands(behavior, symbols, version, abi_factory):
    """Keep prior recipes byte-identical. Never sample an unrelated player's position."""
    if version not in (None, SCHEMA):
        return None
    selection = _support(behavior)
    if not selection:
        return None
    literal, field = selection
    abi = abi_factory([], symbols, None)
    if not _verify_support(abi, field):
        return None
    guards = f"""        var actor = ({_SOURCE}) values.get("source");
        if (actor == null || actor.getPlayer() == null) return 0;
        var player = actor.getPlayer();
        if (player.level() != actor.getLevel() || !player.onGround()) return 0;
        var target = player.getOnPos();
        if (target == null || player.level().getBlockState(target).getBlock() != {_BLOCKS}.{field}) return 0;
"""
    ports = [(_POS, "__mmmSupport", "target")]
    if re.search(r"\bwhile holding\b", behavior["trigger"], re.I):
        if re.search(r"\b(?:either|both|off[ -]?hand|left hand)\b", behavior["trigger"], re.I):
            return None
        if not abi.field(_HAND, "MAIN_HAND", {_HAND}):
            return None
        ports.append((_HAND, "__mmmHand", _HAND + ".MAIN_HAND"))
    return literal, guards, ports
