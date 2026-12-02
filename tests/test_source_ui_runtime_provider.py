"""Dynamic source providers and custom membership must reach actual generated UI transport."""
import json, os, shutil, subprocess
from pathlib import Path
from dataclasses import replace
import pytest
from test_source_ui_delivery import fixture
from minecraft_mod_ai.source_ui_delivery import (
    RECIPIENT_BINDING_KEY, author_ui_recipient_bindings, plan_ui_delivery_contracts,
)
from minecraft_mod_ai.source_ui_runtime_provider import (
    provider_body, provider_registration, verify_ui_runtime_provider, _prove_receiver,
)
from minecraft_mod_ai.source_platform_member_units import source_platform_units
from minecraft_mod_ai.source_sync_callback import sync_callback_name
from minecraft_mod_ai.source_platform_work import source_platform_work
from minecraft_mod_ai.host_version_catalog import host_target

PLAYER = "net.minecraft.server.level.ServerPlayer"

def setup_plan():
    plan = fixture(scope="custom_team")
    rows = plan.structured_sections["state_model"]["specification"]["variables"]
    rows.append({"name": "custom_team_id", "owner": "player", "type": "string",
                 "unit": "team identifier", "default": "", "domain": "server assigned membership"})
    sync = plan.structured_sections["authority_and_network"]["specification"]["synchronization"][0]
    sync["state"] = "pressure, health"
    bindings = author_ui_recipient_bindings(object(), plan)
    return replace(plan, content_design={RECIPIENT_BINDING_KEY: bindings})

def route_plan(plan):
    routes = plan_ui_delivery_contracts(plan, minecraft_version="26.2")
    route, = routes.values()
    row = plan.structured_sections["authority_and_network"]["specification"]["synchronization"][0]
    atom = {**source_platform_units([{"record_ref": route["record_ref"], "record": row}],
                                   side="COMMON")[0]["source_platform_atomic"], "record": row}
    callback = {"parameters": [PLAYER]}
    producer = {"expression": "serverPlayer.getHealth()", "java_type": "float",
                "provenance": "checked_callback_member_type_unverified"}
    provider = {"atom": atom, "ui_runtime_provider": True, "ui_delivery": route,
                "network_owner": "proof.AuthoredNetworkSync", "method": sync_callback_name(atom),
                "callback_event": callback, "unbound_state_names": ["health"],
                "value_sources": {"health": {"kind": "runtime_producer",
                    "expression": producer["expression"], "java_type": "float", "producer": producer}}}
    return routes, route, atom, provider

def test_dynamic_obligation_remains_a_real_common_source_job():
    plan = setup_plan()
    routes, route, atom, provider = route_plan(plan)
    assert route["runtime_provider"]
    assert route["fields"]["health"]["runtime_provider"]
    assert route["fields"]["pressure"]["scope"] == "custom_team"
    assert any(r.record_ref == route["record_ref"] and r.side == "COMMON"
               for r in source_platform_work(plan, host_target("26.2")))
    from minecraft_mod_ai.source_ui_delivery_java import render_ui_delivery_members
    server = render_ui_delivery_members(routes)["server_members"]
    assert "readState_custom_team_id(context)" in server
    assert ".apply(player)" in server
    assert "registerUiProvider_" + route["route_id"][:24] in server

def test_exact_provider_body_registration_and_checked_recipient():
    routes, route, atom, provider = route_plan(setup_plan())
    from minecraft_mod_ai.java_region_parser import _parse
    symbols = {PLAYER: {"kind": "CLASS", "owner": PLAYER, "access": 1},
               PLAYER + "#getHealth": {"kind": "METHOD", "name": "getHealth",
                    "owner": PLAYER, "parameters": [], "return_type": "float", "access": 1}}
    params = [{"type": PLAYER, "name": "serverPlayer"}]
    source = provider["value_sources"]["health"]["producer"]
    _prove_receiver(provider, source, "health", params, symbols)
    with pytest.raises(ValueError):
        _prove_receiver(provider, {**source, "expression": "42.0f"}, "health", params, symbols)
    body = provider_body(provider)
    registration = provider_registration("Owner", provider)
    java = ("class Owner { private static void producer() {" + registration + "}"
            "private static java.util.Map<String,Object> " + provider["method"] +
            "(" + PLAYER + " serverPlayer) {" + body + "}}")
    raw, tree = _parse(java)
    nested = tree.named_children[0]
    producer = nested.child_by_field_name("body").named_children[0]
    assert verify_ui_runtime_provider(raw, nested, producer, atom, provider, route)["transfer_structurally_present"]
    raw, tree = _parse(java.replace("serverPlayer.getHealth()", "0.0f"))
    nested = tree.named_children[0]
    with pytest.raises(ValueError, match="BODY_DRIFT"):
        verify_ui_runtime_provider(raw, nested, nested.child_by_field_name("body").named_children[0], atom, provider, route)

def test_custom_membership_contract_required():
    plan = setup_plan()
    plan.structured_sections["state_model"]["specification"]["variables"].pop()
    from minecraft_mod_ai.production_state_compiler import render_production_state_java
    with pytest.raises(ValueError, match="CUSTOM_TEAM_MEMBERSHIP_STATE_REQUIRED"):
        render_production_state_java(plan.structured_sections["state_model"], package_name="proof")

def test_generated_custom_membership_and_dynamic_transport_java(tmp_path):
    jar = os.environ.get("MMM_UI_TEST_GSON_JAR")
    if not jar or not Path(jar).is_file() or not shutil.which("javac") or not shutil.which("java"):
        pytest.skip("Java and Gson test jar required")
    from minecraft_mod_ai.source_ui_delivery_java import render_ui_delivery_members
    from minecraft_mod_ai.production_state_compiler import render_production_state_java
    plan = setup_plan()
    routes, route, atom, provider = route_plan(plan)
    ui = render_ui_delivery_members(routes)
    (tmp_path / "AuthoredStateModel.java").write_text(render_production_state_java(
        plan.structured_sections["state_model"], package_name="", ui_deliveries=routes), encoding="utf-8")
    getter = route["recipients"][0]["getters"]
    second = route["recipients"][1]["getters"]
    code = """import com.google.gson.*;
import java.util.*;
import java.nio.charset.StandardCharsets;
class DynamicUiTest {
    static class ServerPlayer {
        final UUID id = UUID.randomUUID();
        float health;
        ServerPlayer(float h) { health = h; }
        UUID getUUID() { return id; }
        float getHealth() { return health; }
    }
    record AuthoredStateSyncPayload(String json) {}
    static class ServerPlayNetworking {
        static Map<ServerPlayer,List<String>> packets = new HashMap<>();
        static void send(ServerPlayer p, AuthoredStateSyncPayload payload) {
            packets.computeIfAbsent(p,k -> new ArrayList<>()).add(payload.json());
        }
        static JsonObject latest(ServerPlayer p) {
            return JsonParser.parseString(packets.get(p).getLast()).getAsJsonObject();
        }
    }
    static class AuthoredNetworkSync {
        static Gson GSON = new Gson();
        static int MAX_PAYLOAD_BYTES = 4096;
""" + ui["server_members"] + """
    }
    static class Client {
        static Gson GSON = new GsonBuilder().setObjectToNumberStrategy(ToNumberPolicy.BIG_DECIMAL).create();
""" + ui["client_members"] + """
    }
    private static Map<String,Object> provider(ServerPlayer serverPlayer) {
""" + provider_body(provider) + """
    }
    static void check(boolean b) { if (!b) throw new AssertionError(); }
    public static void main(String[] args) {
        var a = new ServerPlayer(12.5f); var b = new ServerPlayer(4.0f);
        var aCtx = Map.<String,Object>of("player", a.id.toString());
        var bCtx = Map.<String,Object>of("player", b.id.toString());
        AuthoredStateModel.writeState_custom_team_id("red", aCtx);
        AuthoredStateModel.writeState_custom_team_id("blue", bCtx);
        AuthoredStateModel.writeState_pressure(7L, aCtx);
        AuthoredStateModel.writeState_pressure(99L, bCtx);
        var forged = Map.<String,Object>of("player", a.id.toString(), "custom_team", "blue");
        check(AuthoredStateModel.readState_pressure(forged) == 7L);
        try { AuthoredStateModel.readState_pressure(Map.of("custom_team","blue")); throw new AssertionError(); }
        catch (IllegalArgumentException expected) {}
        AuthoredNetworkSync.syncUi(a,true);
        check(!ServerPlayNetworking.packets.containsKey(a));
        AuthoredNetworkSync.REGISTER(DynamicUiTest::provider);
        AuthoredNetworkSync.syncUi(a,true); AuthoredNetworkSync.syncUi(b,true);
        Client.receiveUi(ServerPlayNetworking.latest(a));
        check(Client.FIRST_HEALTH().toString().equals("12.5"));
        check(Client.SECOND_PRESSURE().toString().equals("7"));
        Client.receiveUi(ServerPlayNetworking.latest(b));
        check(Client.SECOND_HEALTH().toString().equals("4.0"));
        check(Client.FIRST_PRESSURE().toString().equals("99"));
        a.health = 10.0f;
        AuthoredNetworkSync.syncUi(a,false);
        Client.receiveUi(ServerPlayNetworking.latest(a));
        check(Client.SECOND_HEALTH().toString().equals("10.0"));
        AuthoredStateModel.writeState_custom_team_id("blue", aCtx);
        AuthoredNetworkSync.syncUi(a,false);
        Client.receiveUi(ServerPlayNetworking.latest(a));
        check(Client.FIRST_PRESSURE().toString().equals("99"));
        AuthoredStateModel.writeState_custom_team_id("", aCtx);
        AuthoredNetworkSync.syncUi(a,false);
        Client.receiveUi(ServerPlayNetworking.latest(a));
        check(Client.FIRST_PRESSURE() == null && Client.SECOND_HEALTH() == null);
    }
}
"""
    for old,new in {"REGISTER": "registerUiProvider_" + route["route_id"][:24],
                    "FIRST_HEALTH": getter["health"], "FIRST_PRESSURE": getter["pressure"],
                    "SECOND_HEALTH": second["health"], "SECOND_PRESSURE": second["pressure"]}.items():
        code = code.replace(old,new)
    path = tmp_path / "DynamicUiTest.java"
    path.write_text(code, encoding="utf-8")
    cmd = ["javac", "-cp", jar, "-encoding", "UTF-8", "-d", str(tmp_path),
           str(path), str(tmp_path / "AuthoredStateModel.java")]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    result = subprocess.run(["java", "-cp", str(tmp_path) + os.pathsep + jar, "DynamicUiTest"],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


def test_existing_runtime_scheduler_resolves_actual_recipient_value():
    from minecraft_mod_ai.source_ui_runtime_provider import materialize_ui_runtime_provider
    routes, route, atom, provider = route_plan(setup_plan())
    provider["work"] = {"trigger": "change"}
    provider.pop("value_sources")
    symbols = {PLAYER: {"kind": "CLASS", "owner": PLAYER, "access": 1},
               PLAYER + "#getHealth": {"kind": "METHOD", "name": "getHealth",
                    "owner": PLAYER, "parameters": [], "return_type": "float", "access": 1}}
    result = materialize_ui_runtime_provider(object(), provider, symbols=symbols,
        original_requirement="Show the current health of the receiving player.")
    assert result["health"]["expression"] == "serverPlayer.getHealth()"
    assert result["health"]["producer"]["source_symbol_ref"] == PLAYER + "#getHealth"


def test_dynamic_only_route_does_not_require_invented_state_model():
    from minecraft_mod_ai.source_ui_delivery import ui_delivery_requires_state
    from minecraft_mod_ai.typed_plan_production import _network_policy_files
    plan = fixture()
    plan.structured_sections.pop("state_model")
    row = plan.structured_sections["authority_and_network"]["specification"]["synchronization"][0]
    row["state"] = "health"
    bindings = author_ui_recipient_bindings(object(), plan)
    plan = replace(plan, content_design={RECIPIENT_BINDING_KEY: bindings})
    routes = plan_ui_delivery_contracts(plan, minecraft_version="26.2")
    assert routes and not ui_delivery_requires_state(routes)
    files = _network_policy_files(package_name="proof", mod_id="proofmod", state_section={},
        config={"__covers": [], "sync_interval_ticks": 20, "max_payload_bytes": 4096},
        minecraft_version="26.2", synchronization_records=[row], ui_deliveries=routes)
    assert "AuthoredStateModel" not in files["src/main/java/proof/AuthoredNetworkSync.java"]


def test_nonformula_composition_uses_actual_scheduler_receipt(monkeypatch):
    from minecraft_mod_ai.source_ui_runtime_provider import materialize_ui_runtime_provider
    routes, route, atom, provider = route_plan(setup_plan())
    provider["work"] = {"trigger": "change"}
    provider["unbound_state_names"] = ["health_summary"]
    provider.pop("value_sources")
    symbols = {PLAYER: {"kind": "CLASS", "owner": PLAYER, "access": 1},
               PLAYER + "#getHealth": {"kind": "METHOD", "name": "getHealth",
                    "owner": PLAYER, "parameters": [], "return_type": "float", "access": 1}}
    class Router:
        calls = 0
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            assert data_name.startswith("runtime_producer_type_")
            self.calls += 1
            return {"java_type": "java.util.Map"}
    def lower(router, messages, *, data_name, validate, **kwargs):
        assert data_name.startswith("runtime_producer_graph_")
        expression = 'java.util.Map.of("health", serverPlayer.getHealth())'
        validate(expression)
        return expression
    monkeypatch.setattr("minecraft_mod_ai.host_typed_callback.compile_standalone_value", lower)
    router = Router()
    result = materialize_ui_runtime_provider(router, provider, symbols=symbols,
        original_requirement="Show a health summary from the actual player health.")
    assert result["health_summary"]["producer"]["source_work_receipt"]
    assert router.calls == 1
    assert "serverPlayer.getHealth()" in provider_body(provider)


def test_public_level_observation_is_recipient_bound_and_not_global_access():
    from minecraft_mod_ai.ui_public_world_read import public_world_read
    level = "net.minecraft.server.level.ServerLevel"
    params = [{"name": "serverPlayer", "type": PLAYER}]
    symbols = {
        "bridge": {"kind": "METHOD", "owner": PLAYER, "name": "level",
                   "access": 1, "parameters": [], "return_type": level},
        "time": {"kind": "METHOD", "owner": level, "name": "getGameTime",
                 "access": 1, "parameters": [], "return_type": "long"},
        "private": {"kind": "METHOD", "owner": level, "name": "getAllEntities",
                    "access": 1, "parameters": [], "return_type": "java.util.List"},
    }
    plan = public_world_read("game_time", params, symbols)
    assert plan["expression"] == "serverPlayer.level().getGameTime()"
    _prove_receiver({}, plan, "game_time", params, symbols)
    assert public_world_read("all_entities", params, symbols) is None
    assert public_world_read("game_time", params, symbols,
                             binding={"verified_symbol_ref": "private"}) is None
    with pytest.raises(ValueError):
        _prove_receiver({}, {**plan, "expression": "serverPlayer.level().getAllEntities()",
                             "java_type": "java.util.List"}, "all_entities", params, symbols)


def test_production_network_serializes_registered_objects_by_stable_id():
    from minecraft_mod_ai.typed_network_mojang import render_mojang_network_policy_files
    routes, _, _, _ = route_plan(setup_plan())
    files = render_mojang_network_policy_files(package_name="proof", mod_id="proof",
        field_types={}, interval=1, max_bytes=8192, ui_deliveries=routes)
    server = next(code for path, code in files.items() if path.endswith("/AuthoredNetworkSync.java"))
    assert "BuiltInRegistries.ITEM.getKey(item)" in server
    assert "BuiltInRegistries.BLOCK.getKey(block)" in server
    assert 'result.add("count", encodeUiValue(stack.getCount()' in server
    assert 'Duplicate UI map key' in server
    assert "MMM_UI_NATIVE_VALUE" not in server
