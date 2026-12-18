"""Sample explicit player-owned daily work at the end of a server player tick."""
from __future__ import annotations

import hashlib
import re

from .inspected_clock_member import CONSTANTS, LEVEL, SERVER, _read_member

PLAYER = "net.minecraft.server.level.ServerPlayer"
TICK = PLAYER + "#tick()V"
MODE = "host_player_daily_attempt"
_DAILY = re.compile(
    r"^(?:[A-Za-z_]\w*\s+)?(?:on\s+)?(?:the\s+)?server tick,?\s+"
    r"(?:every|each|once per) (?:in[- ]game|world|game) day"
    r"(?:, evaluated after [\w -]+ detection)?"
    r"(?:,? with a 1-in-game-day cooldown)?[.]?$", re.I)


def player_daily(row, owners):
    return bool(row.get("source_status") == "grounded" and row.get("state_writes")
                and _DAILY.fullmatch(str(row.get("trigger") or "").strip())
                and all(owners.get(name) == "player" for name in row["state_writes"]))


def verified_tick(symbols, contract_check, behavior_id):
    from .source_owned_custom_event import site_satisfies_callback_contract
    from .source_occurrence_error import SourceHookUnavailable

    method = symbols.get(TICK, {})
    checks = [
        _read_member(symbols, PLAYER, "tick", "void") == TICK,
        _read_member(symbols, PLAYER, "level", LEVEL),
        _read_member(symbols, PLAYER, "getUUID", "java.util.UUID"),
        _read_member(symbols, LEVEL, "getServer", SERVER),
        _read_member(symbols, LEVEL, "getOverworldClockTime", "long"),
        _read_member(symbols, CONSTANTS, "TICKS_PER_GAME_DAY", "int", static=True, field=True),
    ]
    if (not all(checks) or method.get("descriptor") != "()V"
            or any(symbols[k].get("side") == "CLIENT" for k in (TICK, PLAYER))
            or not site_satisfies_callback_contract(symbols, TICK, contract_check)):
        raise SourceHookUnavailable(behavior_id, reason="player_daily_tick_abi_required", inspected=1)
    return TICK, True, None


def player_day(row, event):
    return bool(event and event.get("sampled_state_tick") is True
                and event.get("provenance") == "verified_source_site_mixin"
                and event.get("source_site_ref") == TICK
                and list(event.get("parameters", ())) == [PLAYER]
                and _DAILY.fullmatch(str(row.get("trigger") or "").strip()))


def _field(row):
    return "sampledDay" + hashlib.sha256(row["behavior_id"].encode()).hexdigest()[:20]


def history_members(rows, events):
    for row in rows or ():
        if player_day(row, (events or {}).get(row["behavior_id"])):
            yield (f"private final java.util.Map<{SERVER}, java.util.Map<java.util.UUID, Long>> "
                   f"{_field(row)} = new java.util.WeakHashMap<>();")


def day_guard(row, player):
    # Start with a baseline. Reconnects and dimension changes share one high
    # water mark per UUID and running server. Never synthesize missed effects.
    return "\n".join([
        f"final long mmmDay = java.lang.Math.floorDiv({player}.level().getOverworldClockTime(), "
        f"(long) {CONSTANTS}.TICKS_PER_GAME_DAY);",
        f"final java.util.Map<java.util.UUID, Long> mmmDays = this.{_field(row)}"
        f".computeIfAbsent({player}.level().getServer(), ignored -> new java.util.HashMap<>());",
        f"final Long mmmPriorDay = mmmDays.putIfAbsent({player}.getUUID(), mmmDay);",
        "if (mmmPriorDay == null || mmmDay <= mmmPriorDay.longValue()) return;",
        f"mmmDays.put({player}.getUUID(), mmmDay);",
        "",
    ])
