"""Causal boundary between Minecraft world occurrences and explicit UI actions.

A player's participation in a physical event does not turn it into a user
command.  The original trigger and inspected event ABI control ownership;
a planner-authored `server_action` may only supplement a separate, expressly
requested UI operation. This module does NOT certify effect correctness.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

# The categories describe Minecraft observable events, not feature-specific
# prompts.  Unknown occurrences remain unclassified rather than silently
# becoming a command.
# Selection can prepare the held stack for a later world activation. The
# selection alone (or a click on an inventory slot) is not a block event.
_ACTOR = r"^\s*(?:(?:when|once)\s+)?(?:(?:the|a)\s+)?(?:player|user)\s+"
_PLAYER_ACTOR = re.compile(_ACTOR, re.I)
_ITEM_SELECTION = re.compile(
    _ACTOR + r"(?:selects?|chooses?|equips?)\s+[^.;,]{0,64}?\b"
    r"(?:(?:item|stack|tool)\b|from\s+(?:(?:their|the)\s+)?(?:inventory|hotbar)\b)"
    r"(?:\s+while\s+[^.;,]{1,120}?)?\s*,?\s+(?:and(?:\s+then)?|then)\s+",
    re.I)
_ACTIVATE_TARGET = re.compile(
    r"(?:activates?|taps?)(?:\s*\((?:clicks?|taps?|right[- ]clicks?)"
    r"(?:\s*(?:/|or)\s*(?:clicks?|taps?|right[- ]clicks?))*\))?\s+"
    r"(?:on\s+)?(?:(?:the|a|an|this|that|targeted|selected|placed|tilled|soil)\s+)*"
    r"(?:block|tile|farmland|station)\b(?!\s+(?:button|icon|menu|screen|slot|control)\b)", re.I)
_UI_LOCATION = re.compile(
    r"\s+(?:in|on|inside|within)\s+(?:(?:a|the|an)\s+)?(?:\w+\s+){0,3}"
    r"(?:screen|gui|menu|dialog|inventory|hotbar|interface)\b", re.I)
# Right-clicking an in-world target is use, not destruction. In particular
# a past participle describing an input item ("harvested crops") is not
# an event. Keep these modality patterns independent of any mod theme.
_BLOCK_USE = re.compile(
    r"\b(?:right[\s-]*click(?:s|ed|ing)?|interact(?:s|ed|ing)?\s+with|"
    r"use(?:s|d|ing)?\s+(?:on|against))\s+"
    r"(?:(?:on|the|a|an|any|fully|grown|tilled|targeted|registered)\s+)*"
    r"[^.;,]{0,100}\b(?:blocks?|farmland|tiles?|stations?|crops?)\b"
    r"|(?:블록|농지|작물|타일|작업대).{0,30}(?:우클릭|우\s*클릭|상호작용)"
    r"|(?:우클릭|우\s*클릭).{0,30}(?:블록|농지|작물|타일|작업대)", re.I)
# A left click is a distinct attack occurrence, not right-click use and
# not necessarily completed block destruction.
_BLOCK_ATTACK = re.compile(
    r"\b(?:left[\s-]*click(?:s|ed|ing)?|attack(?:s|ed|ing)?)\s+"
    r"[^.;,]{0,100}\b(?:blocks?|farmland|tiles?|stations?|crops?)\b"
    r"|(?:블록|농지|작물|타일|작업대).{0,30}(?:좌클릭|좌\s*클릭)"
    r"|(?:좌클릭|좌\s*클릭).{0,30}(?:블록|농지|작물|타일|작업대)", re.I)
_ATTACK_BLOCK_ID = "net.fabricmc.fabric.api.event.player.AttackBlockCallback#EVENT"
_ATTACK_BLOCK_PARAMS = (
    "net.minecraft.world.entity.player.Player", "net.minecraft.world.level.Level",
    "net.minecraft.world.InteractionHand", "net.minecraft.core.BlockPos",
    "net.minecraft.core.Direction",
)
_UI_TARGET = re.compile(
    r"\b(?:button|menu option|screen control|gui control|inventory slot)\b"
    r"|(?:버튼|메뉴 항목|화면 버튼)", re.I)
_HARVEST = re.compile(
    r"^(?:the )?player harvests? (?:a |the )?(?:mature )?crop on (?:a |the )?farmland tile\b", re.I)
_OCCURRENCE_PATTERNS = (
    ("block_break", _HARVEST),
    ("block_break", re.compile(
        r"\b(?:min(?:e|es|ed|ing)|break(?:s|ing)?|broke|broken|harvest(?:s|ed|ing)?)\b"
        r".{0,100}\b(?:blocks?|ores?|stone|wood|logs?|resource(?:s|_nodes)?)\b"
        r"|\b(?:blocks?|ores?|stone|wood|logs?)\b.{0,100}"
        r"\b(?:min(?:e|es|ed|ing)|break(?:s|ing)?|broke|broken|harvest(?:s|ed|ing)?)\b"
        r"|(?:블록|광석|자원|나무).{0,45}(?:캐|채굴|파괴|부수|캔)|"
        r"(?:채굴|파괴|부수).{0,45}(?:블록|광석|자원|나무)", re.I)),
    ("entity_death", re.compile(
        r"\b(?:entit(?:y|ies)|mobs?|players?|creatures?)\b.{0,65}"
        r"\b(?:die|dies|died|death|killed|slain)\b|"
        r"\b(?:die|dies|died|death|killed|slain)\b.{0,65}"
        r"\b(?:entit(?:y|ies)|mobs?|players?|creatures?)\b|"
        r"(?:몹|엔티티|플레이어).{0,35}(?:죽|사망|처치)", re.I)),
    ("entity_damage", re.compile(
        r"\b(?:entit(?:y|ies)|mobs?|players?|creatures?)\b.{0,65}"
        r"\b(?:hurt|damage|damaged|attacked|hit|hits)\b|"
        r"\b(?:hurt|damage|damaged|attacked|hit|hits)\b.{0,65}"
        r"\b(?:entit(?:y|ies)|mobs?|players?|creatures?)\b|"
        r"(?:몹|엔티티|플레이어).{0,35}(?:피해|데미지|공격)", re.I)),
    ("dimension_change", re.compile(
        r"\b(?:reach(?:es|ed)?|arriv(?:es|ed|ing)?|enter(?:s|ed|ing)?|"
        r"travel(?:s|ed|ing)?|chang(?:es|ed|ing)?|switch(?:es|ed|ing)?)\b"
        r".{0,96}\b(?:planet|dimension|world|level|location)\b|"
        r"(?:차원|월드|행성).{0,35}(?:이동|도착|진입)|"
        r"(?:이동|도착|진입).{0,35}(?:차원|월드|행성)", re.I)),
    ("player_respawn", re.compile(r"\b(?:player|user)\b.{0,50}\brespawn(?:s|ed|ing)?\b|플레이어.{0,35}리스폰", re.I)),
)
# Only matching inspected listener categories may claim a native occurrence.
_EVENT_MARKERS = {
    "block_use": ("useblockcallback#event", "useblockevent", "playerinteractevent#rightclickblock"),
    "block_attack": ("attackblockcallback#event", "playerinteractevent#leftclickblock"),
    "block_break": ("playerblockbreakevents#after", "playerblockbreakevents#before", "blockbreakevent", "afterblockbreak"),
    "entity_death": ("entitydeathevent", "livingentityevents#afterdeath", "serverlivingentityevents#afterdeath", "afterentitydeath"),
    "entity_damage": ("entitydamageevent", "livingentityevents#afterdamage", "serverlivingentityevents#afterdamage", "afterentitydamage"),
    "dimension_change": ("afterplayerchangelevel", "afterplayerchangeworld", "playerchangedimension"),
    "player_respawn": ("afterplayerrespawn", "afterplayercopy", "playerrespawn"),
}
# Exact inspected SAMs for the split block-use ABI in Fabric 26.2.
_BLOCK_EVENT_OWNER = "net.fabricmc.fabric.api.event.player.BlockEvents"
_BLOCK_EVENT_PARAMS = (
    "net.minecraft.world.level.block.state.BlockState",
    "net.minecraft.world.level.Level", "net.minecraft.core.BlockPos",
    "net.minecraft.world.entity.player.Player",
)
_BLOCK_HIT = "net.minecraft.world.phys.BlockHitResult"
_MODERN_BLOCK_USE = {
    _BLOCK_EVENT_OWNER + "#USE_WITHOUT_ITEM": (
        "useWithoutItem", (*_BLOCK_EVENT_PARAMS, _BLOCK_HIT)),
    _BLOCK_EVENT_OWNER + "#USE_ITEM_ON": (
        "useItemOn", ("net.minecraft.world.item.ItemStack", *_BLOCK_EVENT_PARAMS,
                      "net.minecraft.world.InteractionHand", _BLOCK_HIT)),
}
_HELD_ITEM = re.compile(r"\b(?:holding|held item|held stack|item in hand)\b", re.I)
_EMPTY_HAND = re.compile(r"\b(?:empty[- ]hand(?:ed)?|without (?:an? )?item)\b", re.I)

_UI_WORDS = re.compile(
    r"\b(?:confirm(?:s|ed)?|click(?:s|ed)?|press(?:es|ed)?|choose(?:s)?|select(?:s|ed)?|"
    r"purchase(?:s|d)?|buy|buys|sell|sells|submit(?:s|ted)?|command|button|menu|gui|dialog)\b"
    r"|(?:확인(?:한다|함)?|클릭|버튼|메뉴|선택|구매|판매|명령어|UI)", re.I)


# The leading actor/verb identifies an activation, not a condition or a
# description of an ingredient. A named screen (including Java-style
# identifiers) is a UI surface only when the primary action targets it.
_UI_ACTIVATION = re.compile(
    r"^\s*(?:(?:when|once)\s+)?(?:(?:the|a)\s+)?(?:player|user)\s+"
    r"(?:(?:explicitly|manually|actively|deliberately)\s+)*"
    r"(?:confirm(?:s|ed)?|select(?:s|ed)?|choose(?:s)?|submit(?:s|ted)?|"
    r"press(?:es|ed)?|click(?:s|ed)?)\b", re.I)
_UI_SURFACE = re.compile(r"\b(?:screen|gui|menu|dialog|button|inventory slot)\b", re.I)
_GUARD_START = re.compile(r"\b(?:while|provided that|unless|if|after|when)\b", re.I)


def _explicit_ui_activation(trigger):
    match = _UI_ACTIVATION.match(trigger)
    if match is None:
        return False
    target = _GUARD_START.split(trigger[match.end():], maxsplit=1)[0]
    target = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", target)
    return bool(_UI_SURFACE.search(target))


def _primary_trigger(text):
    primary = re.split(r"[;\n]|(?<=[.!?])\s+", text, maxsplit=1)[0]
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", primary)


def _block_use_activation(primary):
    # Require a direct actor and target. A screen action, a guard about an
    # earlier click or an automatic block update cannot supply the position.
    prefix = _ITEM_SELECTION.match(primary) or _PLAYER_ACTOR.match(primary)
    if prefix and not _UI_SURFACE.search(primary[:prefix.end()]):
        activation = _ACTIVATE_TARGET.match(primary, prefix.end())
        if activation and not _UI_LOCATION.match(primary, activation.end()):
            return activation
    return _BLOCK_USE.search(primary)


def _uses_held_item(trigger):
    trigger = _primary_trigger(trigger)
    if _HELD_ITEM.search(trigger):
        return True
    selection = _ITEM_SELECTION.match(trigger)
    if not selection:
        return False
    return bool(_ACTIVATE_TARGET.match(trigger, selection.end())
                or _BLOCK_USE.match(trigger, selection.end()))


def occurrence_family(behavior: Mapping | str | None) -> str | None:
    """Identify a physical event only from the original *trigger*, not effects."""
    if isinstance(behavior, Mapping):
        text = str(behavior.get("trigger") or "")
    else:
        text = str(behavior or "")
    primary = _primary_trigger(text)
    if _explicit_ui_activation(primary):
        return None
    physical = [("block_use", _block_use_activation(primary)),
                ("block_attack", _BLOCK_ATTACK.search(primary))]
    # Prefer the first actual activation, not a later guard or independent
    # right-click alternative. Compound alternatives are projected separately.
    physical = [(family, match) for family, match in physical if match is not None
                and not _UI_TARGET.search(primary[:match.end()])]
    if physical:
        return min(physical, key=lambda item: item[1].start())[0]
    # Do not read a historical resource adjective or a world prerequisite
    # as the activation of an explicitly named UI control.
    if _UI_TARGET.search(primary) and re.search(
            r"\b(?:click|press|select|choose|confirm|submit)\w*\b|(?:클릭|누르|선택|확인)", primary, re.I):
        return None
    for name, pattern in _OCCURRENCE_PATTERNS:
        if pattern.search(primary):
            return name
    return None


def is_native_world_occurrence(behavior: Mapping | str | None) -> bool:
    return occurrence_family(behavior) is not None


def inspected_event_matches_original(behavior: Mapping, event: Mapping | str) -> bool:
    """An event's existence is NOT evidence it observes this original action."""
    family = occurrence_family(behavior)
    if family is None:
        return False
    if isinstance(event, Mapping):
        if event.get("provenance") in {"host_typed_ui_action", "host_source_ui_action"}:
            return False
        event_id = str(event.get("event_id") or "")
    else:
        event_id = str(event)
    if event_id == _ATTACK_BLOCK_ID:
        if family != "block_attack":
            return False
        return not isinstance(event, Mapping) or (
            event.get("method") == "interact"
            and tuple(event.get("parameters") or ()) == _ATTACK_BLOCK_PARAMS
            and event.get("return_type") == "net.minecraft.world.InteractionResult")
    if event_id in _MODERN_BLOCK_USE:
        if family != "block_use":
            return False
        trigger = str(behavior.get("trigger") or "")
        if (event_id.endswith("#USE_WITHOUT_ITEM") and _uses_held_item(trigger)
                or event_id.endswith("#USE_ITEM_ON") and _EMPTY_HAND.search(trigger)):
            return False
        method, parameters = _MODERN_BLOCK_USE[event_id]
        return (not isinstance(event, Mapping) or (
            event.get("method") == method
            and tuple(event.get("parameters") or ()) == parameters
            and event.get("return_type") == "net.minecraft.world.InteractionResult"))
    return _matches_family(behavior, family, event_id)


def _matches_family(behavior, family, event_id):
    if family == "block_break" and _HARVEST.match(_primary_trigger(str(behavior.get("trigger") or ""))):
        return event_id == "net.fabricmc.fabric.api.event.player.PlayerBlockBreakEvents#AFTER"
    normalized = event_id.casefold().replace("_", "").replace("$", ".")
    return any(marker in normalized for marker in _EVENT_MARKERS[family])


def compatible_inspected_events(behavior: Mapping, events: Sequence[Mapping]) -> list[dict]:
    """For known native occurrences, remove unrelated (including UI) hooks."""
    if occurrence_family(behavior) is None:
        return [dict(e) for e in events]
    return [dict(e) for e in events if inspected_event_matches_original(behavior, e)]


def ui_record_is_distinct(behavior: Mapping, record: Mapping) -> bool:
    """Separate explicit UI subtask vs a UI rewrite of the same world event.

    An explicitly selected/purchased UI interaction may coexist with a block
    break requirement. Its own trigger must describe that separate action.
    """
    if occurrence_family(behavior) is None:
        return True
    ui_trigger = str(record.get("trigger") or "")
    if occurrence_family(ui_trigger) is not None:
        return False
    return bool(_UI_WORDS.search(ui_trigger))


def reject_ui_occurrence_substitution(behavior: Mapping, event: Mapping | None = None) -> None:
    """Fail BEFORE source mutation when a physical event becomes a UI event."""
    if occurrence_family(behavior) is None:
        return
    if event is None or (isinstance(event, Mapping) and event.get("provenance") == "host_typed_ui_action"):
        raise ValueError("SOURCE_NATIVE_OCCURRENCE_UI_SUBSTITUTION: "
                         + str(behavior.get("behavior_id") or ""))
    if not inspected_event_matches_original(behavior, event):
        raise ValueError("SOURCE_OCCURRENCE_EVENT_SEMANTIC_MISMATCH: "
                         + str(behavior.get("behavior_id") or ""))


_TICKS = "net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents"
_WORLD_INPUTS = {"net.minecraft.server.level.ServerLevel", "net.minecraft.server.world.ServerWorld"}
_SERVER_INPUT = "net.minecraft.server.MinecraftServer"


def inspected_state_ticks(candidates):
    # Require the inspected owner, field, input and void SAM.
    ticks = {}
    for row in candidates:
        if row.get("event_owner") != _TICKS or row.get("return_type") != "void":
            continue
        params = tuple(row.get("parameters") or ())
        field = row.get("event_field")
        if field in {"END_LEVEL_TICK", "END_WORLD_TICK"} and len(params) == 1 and params[0] in _WORLD_INPUTS:
            ticks["world_state"] = row
        elif field == "END_SERVER_TICK" and params == (_SERVER_INPUT,):
            ticks["server_state"] = row
    return ticks
