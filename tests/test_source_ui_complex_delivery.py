"""Exercise collection/projection/owner delivery with actual generated Java."""
import os
from dataclasses import replace
from pathlib import Path
import shutil
import subprocess

import pytest
from test_source_ui_delivery import fixture
from minecraft_mod_ai.source_ui_delivery import (
    RECIPIENT_BINDING_KEY, author_ui_recipient_bindings, plan_ui_delivery_contracts,
)
from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS
from minecraft_mod_ai.production_state_compiler import render_production_state_java
from minecraft_mod_ai.typed_plan_production import _network_policy_files


def complex_plan():
    plan = fixture()
    section = plan.structured_sections["state_model"]["specification"]
    rid = plan.request_scope["requirements"][0]["requirement_id"]
    section["variables"] = [
        {"name": "items", "type": "list", "owner": "player", "default": "empty_list",
         "unit": "items", "domain": "inventory", "source_requirement_id": rid},
        {"name": "world_data", "type": "map", "owner": "world", "default": "empty_map",
         "unit": "records", "domain": "world", "source_requirement_id": rid},
        {"name": "team_score", "type": "long", "owner": "team", "default": "0",
         "unit": "points", "domain": "nonnegative", "source_requirement_id": rid},
        {"name": "secret", "type": "string", "owner": "server", "default": "secret",
         "unit": "token", "domain": "private", "source_requirement_id": rid},
    ]
    sync = plan.structured_sections["authority_and_network"]["specification"]
    sync["synchronization"] = [
        {"state": "items, world_data, team_score, item_count, total_score",
         "recipients": ["GaugeScreen", "ReadoutScreen"], "trigger": "change", "source_requirement_id": rid}
    ]
    plan.structured_sections["algorithm"] = {"specification": {
        **{key: [] for key in DETAIL_RECORDS["algorithm"]},
        "formulae": [
            {"expression": "item_count = size(items)", "unit": "items", "rounding": "none",
             "clamping": "none", "source_requirement_id": rid},
            {"expression": "total_score = team_score + size(items)", "unit": "points", "rounding": "none",
             "clamping": "none", "source_requirement_id": rid},
        ], "inapplicable_concerns": []}, "constraint_evidence_refs": []}
    bindings = author_ui_recipient_bindings(object(), plan)
    return replace(plan, content_design={**plan.content_design, RECIPIENT_BINDING_KEY: bindings})


def routes_for(plan):
    return plan_ui_delivery_contracts(plan, minecraft_version="26.2")


def test_collection_and_derived_route_has_exact_dependencies_and_membership():
    plan = complex_plan()
    routes = routes_for(plan)
    route, = routes.values()
    assert set(route["fields"]) == {"items", "world_data", "team_score", "item_count", "total_score"}
    assert route["trigger_state"] == ""
    assert route["fields"]["item_count"]["dependencies"] == {"items": {"type": "list", "scope": "player"}}
    assert route["fields"]["total_score"]["dependencies"]["team_score"]["scope"] == "team"
    assert "secret" not in route["fields"]
    assert len(route["recipients"]) == 2
    files = _network_policy_files(package_name="proof", mod_id="proofmod",
        state_section=plan.structured_sections["state_model"],
        config={"__covers": [], "sync_interval_ticks": 20, "max_payload_bytes": 4096},
        minecraft_version="26.2", synchronization_records=plan.structured_sections["authority_and_network"]["specification"]["synchronization"],
        ui_deliveries=routes)
    server = files["src/main/java/proof/AuthoredNetworkSync.java"]
    assert "player.level().dimension().identifier().toString()" in server
    assert "team.getName()" in server and "if (team == null)" in server
    assert "readState_secret" not in server
    assert "encodeUiValue(AuthoredStateModel." + route["fields"]["item_count"]["getter"] in server
    from minecraft_mod_ai.java_region_parser import _parse
    for source in files.values():
        _, tree = _parse(source)
        assert not tree.has_error


def test_unapproved_or_ambiguous_formula_not_converted_to_a_packet():
    plan = complex_plan()
    rows = plan.structured_sections["algorithm"]["specification"]["formulae"]
    rows[0]["expression"] = "item_count = len(secret)"
    assert routes_for(plan) == {}
    rows[0]["expression"] = "item_count = size(items)"
    rows[0]["rounding"] = "ceil"
    assert routes_for(plan) == {}
    rows[0]["rounding"] = "none"
    rows.append(dict(rows[0]))
    assert routes_for(plan) == {}


def test_generated_real_state_model_and_transport_java(tmp_path):
    jar = os.environ.get("MMM_UI_TEST_GSON_JAR")
    if not jar or not Path(jar).is_file() or not shutil.which("javac") or not shutil.which("java"):
        pytest.skip("Java and explicit Gson test jar required")
    from minecraft_mod_ai.source_ui_delivery_java import render_ui_delivery_members
    plan = complex_plan()
    routes = routes_for(plan)
    route, = routes.values()
    ui = render_ui_delivery_members(routes)
    getter = {name: row["getters"] for name, row in [(r["recipient"], r) for r in route["recipients"]]}
    state = render_production_state_java(plan.structured_sections["state_model"],
                                         package_name="", ui_deliveries=routes)
    (tmp_path / "AuthoredStateModel.java").write_text(state, encoding="utf-8")
    code = """import com.google.gson.*;
import java.util.*;
import java.nio.charset.StandardCharsets;
public class ComplexUiTest {
    record Key(String identifier) {}
    record Level(Key dimension) {}
    record Team(String name) { String getName() { return name; } }
    static class ServerPlayer {
        final UUID id = UUID.randomUUID();
        Level level;
        Team team;
        ServerPlayer(String world, String teamName) { level = new Level(new Key(world)); team = new Team(teamName); }
        UUID getUUID() { return id; }
        Level level() { return level; }
        Team getTeam() { return team; }
    }
    record AuthoredStateSyncPayload(String json) {}
    static class ServerPlayNetworking {
        static final Map<ServerPlayer,List<String>> sent = new HashMap<>();
        static void send(ServerPlayer p, AuthoredStateSyncPayload payload) {
            sent.computeIfAbsent(p, ignored -> new ArrayList<>()).add(payload.json());
        }
        static int count(ServerPlayer p) { return sent.getOrDefault(p,List.of()).size(); }
        static JsonObject latest(ServerPlayer p) {
            return JsonParser.parseString(sent.get(p).getLast()).getAsJsonObject();
        }
    }
    static final class Server {
        static final Gson GSON = new Gson();
        static final int MAX_PAYLOAD_BYTES = 4096;
""" + ui["server_members"] + """
    }
    static final class ClientA {
        static final Gson GSON = new GsonBuilder().setObjectToNumberStrategy(ToNumberPolicy.BIG_DECIMAL).create();
""" + ui["client_members"] + """
    }
    static final class ClientB {
        static final Gson GSON = new GsonBuilder().setObjectToNumberStrategy(ToNumberPolicy.BIG_DECIMAL).create();
""" + ui["client_members"] + """
    }
    static void check(boolean ok) { if (!ok) throw new AssertionError(); }
    public static void main(String[] args) {
        var a = new ServerPlayer("world:a", "red");
        var b = new ServerPlayer("world:b", "blue");
        var aCtx = Map.<String,Object>of("player", a.id.toString());
        var bCtx = Map.<String,Object>of("player", b.id.toString());
        AuthoredStateModel.writeState_items(List.of(Map.of("n", 9007199254740993L), "a"), aCtx);
        AuthoredStateModel.writeState_items(List.of("b"), bCtx);
        AuthoredStateModel.writeState_world_data(Map.of("w", List.of("A")), Map.of("world","world:a"));
        AuthoredStateModel.writeState_world_data(Map.of("w", List.of("B")), Map.of("world","world:b"));
        AuthoredStateModel.writeState_team_score(9007199254740993L, Map.of("team","red"));
        AuthoredStateModel.writeState_team_score(41L, Map.of("team","blue"));
        Server.syncUi(a,true); Server.syncUi(b,true);
        ClientA.receiveUi(ServerPlayNetworking.latest(a)); ClientB.receiveUi(ServerPlayNetworking.latest(b));
        check(ClientA.GAUGE_item_count().toString().equals("2"));
        check(ClientA.READOUT_total_score().toString().equals("9007199254740995"));
        check(ClientB.READOUT_total_score().toString().equals("42"));
        check(((List<?>)((Map<?,?>)ClientA.GAUGE_world_data()).get("w")).get(0).equals("A"));
        check(((List<?>)((Map<?,?>)ClientB.GAUGE_world_data()).get("w")).get(0).equals("B"));
        check(((Map<?,?>)((List<?>)ClientA.GAUGE_items()).get(0)).get("n").toString().equals("9007199254740993"));
        try { ((List)ClientA.GAUGE_items()).add("bad"); throw new AssertionError(); }
        catch (UnsupportedOperationException expected) {}
        Server.syncUi(a,false);
        check(ServerPlayNetworking.count(a) == 1);
        AuthoredStateModel.writeState_items(List.of(Map.of("n", 9007199254740994L), "a"), aCtx);
        Server.syncUi(a,false);
        check(ServerPlayNetworking.count(a) == 2);
        ClientA.receiveUi(ServerPlayNetworking.latest(a));
        check(((Map<?,?>)((List<?>)ClientA.READOUT_items()).get(0)).get("n").toString().equals("9007199254740994"));
        a.level = new Level(new Key("world:b")); a.team = new Team("blue");
        Server.syncUi(a,false); ClientA.receiveUi(ServerPlayNetworking.latest(a));
        check(ClientA.READOUT_total_score().toString().equals("43"));
        check(((List<?>)((Map<?,?>)ClientA.GAUGE_world_data()).get("w")).get(0).equals("B"));
        a.team = null;
        Server.syncUi(a,false); ClientA.receiveUi(ServerPlayNetworking.latest(a));
        check(ClientA.GAUGE_items() == null && ClientA.READOUT_total_score() == null);
        check(ClientB.READOUT_total_score().toString().equals("42"));
        a.team = new Team("red");
        AuthoredStateModel.writeState_items(List.of("x".repeat(5000)), aCtx);
        Server.syncUi(a,false);
        check(ClientA.GAUGE_items() == null);
        AuthoredStateModel.writeState_items(List.of("restored"), aCtx);
        Server.syncUi(a,false); ClientA.receiveUi(ServerPlayNetworking.latest(a));
        check(ClientA.GAUGE_item_count().toString().equals("1"));
        ClientA.clearUi();
        check(ClientA.READOUT_items() == null);
    }
}
"""
    for prefix, name in (("GAUGE", "GaugeScreen"), ("READOUT", "ReadoutScreen")):
        for field, method in getter[name].items():
            code = code.replace(prefix + "_" + field + "()", method + "()")
    path = tmp_path / "ComplexUiTest.java"
    path.write_text(code, encoding="utf-8")
    result = subprocess.run(["javac", "-cp", jar, "-encoding", "UTF-8", "-d", str(tmp_path),
                             str(path), str(tmp_path / "AuthoredStateModel.java")],
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    result = subprocess.run(["java", "-cp", str(tmp_path) + os.pathsep + jar, "ComplexUiTest"],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


def test_collection_iteration_is_a_live_ui_data_consumer():
    import json
    from minecraft_mod_ai.source_ui_delivery import presentation_endpoints
    from minecraft_mod_ai.canonical_java_target_contract import assert_canonical_java_target
    endpoints = presentation_endpoints(routes_for(complex_plan()), ["resources_and_ui.assets[0]"], package_name="proof")
    endpoint = next(row for row in endpoints if row["state"] == "items")
    clazz, getter = endpoint["class_name"], endpoint["getter"]
    spec = {"side": "CLIENT", "target_path": "src/client/java/proof/View.java", "bindings": {
        "minecraft_version": "26.2", "source_presentation_entrypoint": "proof.View",
        "source_platform_records_json": json.dumps([{"record_ref": "resources_and_ui.assets[0]",
                                                     "record": {"kind": "ui"}}]),
        "source_presentation_delivery_json": json.dumps([endpoint])}}
    source = f"""package proof;
class View {{
    public void onInitializeClient() {{ ClientHooks.register({clazz}::new); }}
    private static class {clazz} {{
        void render(GuiGraphics gui) {{
            Object data = proof.AuthoredNetworkClient.{getter}();
            if (data instanceof java.util.List<?>) {{
                for (Object item : (java.util.List<?>) data) {{
                    gui.drawString(font, String.valueOf(item), 1, 2, 3);
                }}
            }}
        }}
    }}
}}"""
    assert_canonical_java_target(source, spec)
    with pytest.raises(ValueError, match="SOURCE_UI_DELIVERY_RENDER_REQUIRED"):
        assert_canonical_java_target(source.replace("String.valueOf(item)", '"constant"'), spec)
    with pytest.raises(ValueError, match="SOURCE_UI_DELIVERY_RENDER_REQUIRED"):
        assert_canonical_java_target(source.replace("(java.util.List<?>) data", "java.util.List.of()"), spec)
