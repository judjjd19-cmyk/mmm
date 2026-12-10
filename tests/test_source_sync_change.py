"""Domain transition names must bind actual state ownership, not native events."""
from minecraft_mod_ai.source_sync_change import bind_work, select_change_event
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
    variables = SECTION["specification"]["variables"]
    assert bind_work(WORK, {"specification": {"variables": variables}})[1] == change
    ambiguous = {"specification": {"variables": [*variables, {"name": "phase", "owner": "server"}]}}
    assert bind_work(WORK, ambiguous)[1] is None
    assert bind_work(WORK, {"specification": {"variables": []}})[1] is None

    trigger = "phase_changed emitted by phase_clock when the configured timer ends"
    work, change = bind_work({**WORK, "trigger": trigger}, SECTION)
    assert work["state_names"] == ["current_phase"]
    assert change == {"state_name": "current_phase", "scope": "player", "original_trigger": trigger}
    dotted = bind_work({**WORK, "trigger": "phase.changed"}, SECTION)[1]
    assert dotted == {**change, "original_trigger": "phase.changed"}
    assert bind_work({**WORK, "trigger": "weather.changed"}, SECTION)[1] is None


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


def test_generated_observer_compiles_and_executes_per_player(tmp_path):
    """Execute the actual emitted Java observer against a minimal fake platform.

    This is deliberately not a Minecraft runtime certificate: the test isolates
    the host-owned change detector from any model or real network delivery.
    """
    import shutil
    import subprocess
    import pytest
    if not shutil.which("javac") or not shutil.which("java"):
        pytest.skip("Java compiler and runtime are required for observer execution")
    event = {**EVENT, "event_owner": "net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents"}
    callback = {**event, "parameters": [PLAYER]}
    plan = {"event": event, "callback_event": callback,
            "observation_adapter": {"collection": "getPlayerList().getPlayers()", "player_type": PLAYER},
            "method": "syncSourcePartX", "change_observation": {"state_name": "current_phase", "scope": "player"},
            "bound_state_reads": {"current_phase": {"java_type": "java.lang.String",
                "expression": 'State.readState_current_phase(java.util.Map.of("player", serverPlayer.getUUID()))'}}}
    from minecraft_mod_ai.source_sync_change import observer_field
    from minecraft_mod_ai.first_pass_java_declarations import declaration_header
    field = observer_field(plan)
    registration = sync_registration("Owner", plan)
    field_source = declaration_header("field", field["name"], field) + " = " + field["initializer"] + ";"
    sources = {
        "net/minecraft/server/level/ServerPlayer.java": """package net.minecraft.server.level;
public final class ServerPlayer {
    private final java.util.UUID id = java.util.UUID.randomUUID();
    public java.util.UUID getUUID() { return id; }
}""",
        "net/minecraft/server/MinecraftServer.java": """package net.minecraft.server;
import net.minecraft.server.level.ServerPlayer;
public final class MinecraftServer {
    public final java.util.List<ServerPlayer> players = new java.util.ArrayList<>();
    public PlayerList getPlayerList() { return new PlayerList(); }
    public final class PlayerList {
        public java.util.List<ServerPlayer> getPlayers() { return players; }
    }
}""",
        "net/fabricmc/fabric/api/event/lifecycle/v1/ServerTickEvents.java": """package net.fabricmc.fabric.api.event.lifecycle.v1;
import net.minecraft.server.MinecraftServer;
public final class ServerTickEvents {
    public static final Event END_SERVER_TICK = new Event();
    public static final class Event {
        private java.util.function.Consumer<MinecraftServer> callback;
        public void register(java.util.function.Consumer<MinecraftServer> c) { callback = c; }
        public void fire(MinecraftServer s) { callback.accept(s); }
    }
}""",
        "Owner.java": """
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.level.ServerPlayer;
import net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents;
public class Owner {
""" + field_source + """
    private static final java.util.Map<java.util.UUID,Integer> delivered = new java.util.HashMap<>();
    private static void syncSourcePartX(ServerPlayer p) { delivered.merge(p.getUUID(), 1, Integer::sum); }
    private static void register() { """ + registration + """ }
    static void check(boolean b) { if (!b) throw new AssertionError(); }
    public static void main(String[] args) {
        MinecraftServer s = new MinecraftServer();
        ServerPlayer a = new ServerPlayer(), b = new ServerPlayer();
        s.players.add(a); s.players.add(b);
        State.values.put(a.getUUID(), "a"); State.values.put(b.getUUID(), "b");
        register();
        ServerTickEvents.END_SERVER_TICK.fire(s);
        check(delivered.isEmpty());
        State.values.put(a.getUUID(), "c");
        ServerTickEvents.END_SERVER_TICK.fire(s);
        check(delivered.get(a.getUUID()) == 1 && !delivered.containsKey(b.getUUID()));
        ServerTickEvents.END_SERVER_TICK.fire(s);
        check(delivered.get(a.getUUID()) == 1);
        State.values.put(b.getUUID(), "a");
        ServerTickEvents.END_SERVER_TICK.fire(s);
        check(delivered.get(a.getUUID()) == 1 && delivered.get(b.getUUID()) == 1);
        State.values.put(a.getUUID(), "a");
        ServerTickEvents.END_SERVER_TICK.fire(s);
        check(delivered.get(a.getUUID()) == 2 && delivered.get(b.getUUID()) == 1);
    }
}
class State {
    static final java.util.Map<java.util.UUID,String> values = new java.util.HashMap<>();
    static String readState_current_phase(java.util.Map<String,Object> context) {
        return values.get(context.get("player"));
    }
}"""
    }
    files = []
    for name, source in sources.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
        files.append(str(path))
    subprocess.run(["javac", "-encoding", "UTF-8", "-d", str(tmp_path), *files],
                   check=True, capture_output=True, text=True, timeout=60)
    subprocess.run(["java", "-cp", str(tmp_path), "Owner"],
                   check=True, capture_output=True, text=True, timeout=30)


def test_team_observer_keys_baseline_by_actual_membership_and_recipient():
    from minecraft_mod_ai.source_sync_callback import _scoped_sync_read
    from minecraft_mod_ai.java_region_parser import _parse
    class API:
        def _member_options(self, name):
            if name == EVENT["parameters"][0]:
                return [("a", {"kind": "METHOD", "name": "getPlayerList", "parameters": [],
                              "return_type": "net.minecraft.server.players.PlayerList"})]
            return [("b", {"kind": "METHOD", "name": "getPlayers", "parameters": [],
                          "return_type": "java.util.List", "generic_return_type": "java.util.List<" + PLAYER + ">"})]
    for scope in ("team", "custom_team"):
        change = {"scope": scope, "state_name": "current_phase"}
        event, callback, adapter = select_change_event(change, [EVENT], API())
        member = {"owner": "State", "name": "readState_current_phase", "return_type": "java.lang.String"}
        membership = {"owner": "State", "name": "readState_custom_team_id"}
        identity = ("serverPlayer.getTeam()", "getName()") if scope == "team" else ("serverPlayer", "getUUID()")
        bound = _scoped_sync_read("current_phase", member, scope, identity, membership=membership)
        plan = {"event": event, "callback_event": callback, "observation_adapter": adapter,
                "method": "syncSourcePartX", "change_observation": change,
                "bound_state_reads": {"current_phase": bound}}
        java = sync_registration("Owner", plan)
        assert "__mmmSyncSeenX.remove(serverPlayer); continue;" in java
        assert "java.util.Arrays.asList(" + bound["scope_identity"] in java
        assert "Owner.syncSourcePartX(serverPlayer)" in java
        raw, root = _parse("class Owner { void f() { " + java + " } }")
        assert not root.has_error
