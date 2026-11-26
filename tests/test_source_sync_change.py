"""Domain transition names must bind actual state ownership, not native events."""
from minecraft_mod_ai.source_sync_change import bind_work, change_registration, select_change_event
from minecraft_mod_ai.source_sync_callback import sync_registration

WORK = {"trigger": "phase_changed", "state": "phase_changed", "state_names": ["phase_changed"]}
SECTION = {"specification": {"variables": [{"name": "current_phase", "owner": "player"}],
    "transitions": [{"trigger": "phase_changed", "mutation": [{"target": "current_phase"}]}]}}
EVENT = {"event_id": "net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents#END_SERVER_TICK",
         "event_owner": "net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents",
         "event_field": "END_SERVER_TICK", "return_type": "void",
         "parameters": ["net.minecraft.server.MinecraftServer"]}
PLAYER = "net.minecraft.server.level.ServerPlayer"


def test_bind_domain_event_to_existing_mutated_state():
    work, change = bind_work(WORK, SECTION)
    assert work["state_names"] == ["current_phase"]
    assert change == {"state_name": "current_phase", "scope": "player", "original_trigger": "phase_changed"}
    assert WORK["state_names"] == ["phase_changed"]
    assert bind_work(WORK, {"specification": {"variables": SECTION["specification"]["variables"]}})[1] is None


def test_player_scoped_change_uses_checked_iteration_and_guard():
    class API:
        def _member_options(self, name):
            if name == EVENT["parameters"][0]:
                return [("a", {"kind": "METHOD", "name": "getPlayerList",
                               "parameters": [], "return_type": "net.minecraft.server.players.PlayerList"})]
            return [("b", {"kind": "METHOD", "name": "getPlayers", "parameters": [],
                          "return_type": "java.util.List", "generic_return_type": "java.util.List<" + PLAYER + ">"})]
    work, change = bind_work(WORK, SECTION)
    event, callback, adapter = select_change_event(change, [EVENT], API())
    assert callback["parameters"] == [PLAYER]
    assert event == EVENT
    plan = {"event": event, "callback_event": callback, "observation_adapter": adapter,
            "method": "syncSourcePartX", "change_observation": change,
            "bound_state_reads": {"current_phase": {"java_type": "java.lang.String",
                "expression": 'State.readState_current_phase(java.util.Map.of("player", serverPlayer.getUUID()))'}}}
    java = sync_registration("Owner", plan)
    assert "minecraftServer.getPlayerList().getPlayers()" in java
    assert "if (!__mmmSyncSeenX.containsKey(serverPlayer))" in java
    assert "else if (!java.util.Objects.equals" in java
    assert java.index("Owner.syncSourcePartX(serverPlayer)") < java.rindex("__mmmSyncSeenX.put")
    from minecraft_mod_ai.java_region_parser import _parse
    _parse("class Owner { void f() { " + java + " } }")
