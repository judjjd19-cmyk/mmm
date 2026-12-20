"""Host daily guard is stable across replay and cannot be replaced by a predicate."""
import hashlib

import pytest

from minecraft_mod_ai.block_instance_day_cadence import (
    daily_evidence, daily_mode, day_history, render_daily_guard, require_daily_clock, verify_daily_guard,
    SERVER, LEVEL, CONSTANTS,
)
from minecraft_mod_ai.block_instance_tick_abi import PARAMETERS, PROVENANCE


def event():
    return {"event_owner": "example.Registry", "event_id": "example.Registry#INSTANCE_TICK_ALL",
            "event_field": "INSTANCE_TICK_ALL", "event_interface": "example.Registry.InstanceTickListener",
            "method": "tick", "parameters": PARAMETERS, "return_type": "void", "provenance": PROVENANCE,
            "block_ids": ["example:a", "example:b"], "behavior_id": "advance"}


def row():
    return {"behavior_id": "advance", "requirement_id": "r", "trigger": "Server samples the placed device",
            "effects": "On each in-game day cycle evaluate the device and apply its configured progress.",
            "state_writes": ["progress"]}


def test_only_positive_independent_day_obligation():
    behavior = row()
    assert daily_evidence(behavior)["quote"] == "On each in-game day cycle"
    assert daily_mode(behavior, event()) == "host_instance_daily_attempt"
    assert daily_evidence({**behavior, "trigger": "On each eligible day-transition server tick"})["field"] == "trigger"
    for text in ("When an in-game day changes while a switch is pressed",
                 "Do not repeat within each in-game day",
                 "If the device is older than one in-game day", "On each real-world day"):
        assert daily_evidence({**behavior, "effects": text}) is None
    assert daily_evidence({**behavior, "trigger": "Player right-clicks a placed block"}) is None
    assert daily_evidence({**behavior, "event_binding": "exact#EVENT"}) is None


def test_guard_writes_before_any_effect_and_stable_identity():
    names = ["entity", "level", "pos", "state"]
    e, b = event(), row()
    guard = render_daily_guard(b, e, names)
    assert "level.getServer().overworld().getGameTime()" in guard
    assert "TICKS_PER_GAME_DAY" in guard
    assert ">= __mmmInstanceDay" in guard
    assert day_history(b, e) == day_history({**b, "effects": b["effects"] + " Preserve its state."}, e)
    assert day_history(b, e) != day_history({**b, "behavior_id": "other"}, e)
    suffix = hashlib.sha256(b["behavior_id"].encode()).hexdigest()[:20]
    handler = "handleBehavior" + suffix
    declaration = ", ".join(typ + " " + name for typ, name in zip(PARAMETERS, names, strict=True))
    def source(body):
        return "class Feature { void " + handler + "(" + declaration + ") {" + body + "} }"
    verify_daily_guard(source(guard + "apply();"), b, e, handler)
    for bad in ("apply();", "apply();" + guard, guard.replace(">=", "==") + "apply();",
                "if (false) {" + guard + "} apply();", "//" + guard.replace("\n", " ") + "\napply();"):
        with pytest.raises(ValueError, match="DAILY_GUARD_DRIFT"):
            verify_daily_guard(source(bad), b, e, handler)


def test_exact_clock_member_chain():
    symbols = {owner: {"kind": "CLASS", "owner": owner, "access": 1}
               for owner in (SERVER, LEVEL, CONSTANTS)}
    for owner, member, result, kind, access in (
            (LEVEL, "getServer", SERVER, "METHOD", 1),
            (SERVER, "overworld", LEVEL, "METHOD", 1),
            (LEVEL, "getGameTime", "long", "METHOD", 1),
            (CONSTANTS, "TICKS_PER_GAME_DAY", "int", "FIELD", 25)):
        symbols[owner + "#" + member] = {"kind": kind, "owner": owner, "name": member,
                                         "return_type": result, "parameters": [], "access": access}
    assert len(require_daily_clock(symbols)) == 4
    for ref in require_daily_clock(symbols):
        with pytest.raises(ValueError, match="DAILY_CLOCK_ABI_REQUIRED"):
            require_daily_clock({k: v for k, v in symbols.items() if k != ref})
