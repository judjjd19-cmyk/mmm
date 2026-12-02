from minecraft_mod_ai.runtime_source_graph import pending_runtime_source_work
from minecraft_mod_ai.runtime_source_scheduler import execute_source_work_dag
from minecraft_mod_ai.runtime_shared_level_source import rebind_level_source

LEVEL = "net.minecraft.server.level.ServerLevel"
ACTOR = "net.minecraft.commands.CommandSourceStack"
CLOCK = LEVEL + "#getGameTime()J"
BRIDGE = ACTOR + "#getLevel()Lnet/minecraft/server/level/ServerLevel;"
BINDING = {"binding": "world_state", "original_name": "world time",
           "semantic_status": "host_classified_unbound_read"}


def test_checked_world_source_reuses_expression_with_inspected_command_level():
    before = [{"name": "level", "type": LEVEL}]
    after = [{"name": "source", "type": ACTOR}]
    first = pending_runtime_source_work(
        {"behavior_id": "tick", "requirement_id": "req", "source_quote": "read world time"},
        "world time", required_java_type="long", binding=BINDING,
        inspected_callback=before, source_record_refs=[])
    second = pending_runtime_source_work(
        {"behavior_id": "action", "requirement_id": "req", "source_quote": "show world time"},
        "world time", required_java_type="long", binding=BINDING,
        inspected_callback=after, source_record_refs=[])
    original = {"expression": "level.getGameTime()", "java_type": "long",
                "source_symbol_refs": [CLOCK], "provenance": "host_authored_checked_source_unverified",
                "key_types": {}, "item_types": [], "runtime_verified": False}
    receipt = execute_source_work_dag(first, {
        "occurrence_hook": lambda *_: {"callback_params": before},
        "runtime_producer": lambda *_: original,
        "runtime_consumer": lambda *_: original,
    })
    symbols = {CLOCK: {"kind": "METHOD", "owner": LEVEL, "name": "getGameTime",
                       "return_type": "long", "access": 1},
               BRIDGE: {"kind": "METHOD", "owner": ACTOR, "name": "getLevel",
                        "return_type": LEVEL, "access": 1}}
    plan = {**original, "source_work_receipt": receipt}
    actual = rebind_level_source(plan, second, after, symbols)
    assert actual["expression"] == "source.getLevel().getGameTime()"
    assert actual["source_symbol_refs"] == sorted([CLOCK, BRIDGE])
    assert rebind_level_source(plan, second, after, {CLOCK: symbols[CLOCK]}) is None
