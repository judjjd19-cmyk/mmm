"""Named UI endpoints are real owner-bound data paths, not generic live calls."""
import json
from dataclasses import replace
import pytest

from minecraft_mod_ai.source_ui_delivery import (
    ui_delivery_contracts, presentation_endpoints, remaining_sync_work,
)
from minecraft_mod_ai.typed_plan_production import _network_policy_files
from minecraft_mod_ai.canonical_java_target_contract import assert_canonical_java_target
from minecraft_mod_ai.source_platform_work import source_platform_work
from minecraft_mod_ai.host_version_catalog import host_target
from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS
from test_source_platform_production import _plan


def fixture(*, mixed=False, scope="player"):
    plan = _plan()
    rid = plan.request_scope["requirements"][0]["requirement_id"]
    plan.structured_sections["resources_and_ui"]["specification"]["assets"] = [
        {"kind": "ui", "purpose": "Show the gauge", "production_owner": "GaugeScreen",
         "source_requirement_id": rid},
        {"kind": "screen_contract", "purpose": "Show the readout", "production_owner": "ReadoutScreen",
         "source_requirement_id": rid}]
    plan.structured_sections["state_model"] = {"specification": {
        **{key: [] for key in DETAIL_RECORDS["state_model"]},
        "variables": [{"name": "pressure", "owner": scope, "type": "long",
                       "default": "0", "unit": "unit", "domain": "nonnegative"},
                      {"name": "private_token", "owner": "player", "type": "string",
                       "default": "hidden", "unit": "token", "domain": "private"}],
        "inapplicable_concerns": []}, "constraint_evidence_refs": []}
    plan.structured_sections["authority_and_network"] = {"specification": {
        **{key: [] for key in DETAIL_RECORDS["authority_and_network"]},
        "synchronization": [{"state": "pressure", "trigger": "change",
                             "recipients": ["GaugeScreen", "ReadoutScreen"] + (["BackendService"] if mixed else []),
                             "source_requirement_id": rid}],
        "inapplicable_concerns": []}, "constraint_evidence_refs": []}
    return plan


def test_named_receivers_have_distinct_getters_and_actual_owner_safe_transport():
    plan = fixture()
    sections = plan.structured_sections
    routes = ui_delivery_contracts(sections, minecraft_version="26.2")
    route, = routes.values()
    assert route["common_recipients"] == []
    endpoints = presentation_endpoints(routes, ["resources_and_ui.assets[0]", "resources_and_ui.assets[1]"],
                                      package_name="proof")
    assert {row["recipient"] for row in endpoints} == {"GaugeScreen", "ReadoutScreen"}
    assert len({row["getter"] for row in endpoints}) == 2
    files = _network_policy_files(package_name="proof", mod_id="proofmod",
        state_section=sections["state_model"], config={"__covers": [], "sync_interval_ticks": 20,
        "max_payload_bytes": 4096}, minecraft_version="26.2",
        synchronization_records=sections["authority_and_network"]["specification"]["synchronization"],
        ui_deliveries=routes)
    server = files["src/main/java/proof/AuthoredNetworkSync.java"]
    client = files["src/client/java/proof/AuthoredNetworkClient.java"]
    assert "AuthoredStateModel.readState_pressure(context)" in server
    assert "player.getUUID().toString()" in server
    assert "readState_private_token" not in server
    assert "ServerPlayNetworking.send(player, new AuthoredStateSyncPayload(encoded))" in server
    assert "syncUi(handler.player, true)" in server
    assert "syncUi(player, false)" in server
    assert "sameUiValue(before.values().get(trigger), values.get(trigger))" in server
    assert "uiSnapshots.put(route, values.deepCopy())" in client
    assert "clearUi();" in client
    for endpoint in endpoints:
        assert "public static synchronized Object " + endpoint["getter"] + "()" in client
    from minecraft_mod_ai.java_region_parser import _parse
    for source in files.values():
        _, root = _parse(source)
        assert not root.has_error
    work = source_platform_work(plan, host_target("26.2"))
    assert not any(row.record_ref == route["record_ref"] for row in work)
    assert {row.record_ref for row in work if row.side == "CLIENT"} >= {
        item["presentation_ref"] for item in route["recipients"]}


def test_named_ui_does_not_broadcast_unverified_global_or_world_state():
    for scope in ("server", "world", "team"):
        plan = fixture(scope=scope)
        assert ui_delivery_contracts(plan.structured_sections, minecraft_version="26.2") == {}
    plan = fixture()
    assert ui_delivery_contracts(plan.structured_sections, minecraft_version="1.21.1") == {}


def test_mixed_record_keeps_common_service_work_without_duplicating_ui_recipients():
    plan = fixture(mixed=True)
    routes = ui_delivery_contracts(plan.structured_sections, minecraft_version="26.2")
    route, = routes.values()
    assert route["common_recipients"] == ["BackendService"]
    from minecraft_mod_ai.source_platform_member_units import structured_source_sync
    row = plan.structured_sections["authority_and_network"]["specification"]["synchronization"][0]
    work = structured_source_sync(row, route["record_ref"])
    assert remaining_sync_work(work, route)["recipients"] == ["BackendService"]
    assert any(r.record_ref == route["record_ref"] and r.side == "COMMON"
               for r in source_platform_work(plan, host_target("26.2")))


def test_each_exact_getter_must_reach_its_named_screen_render():
    plan = fixture()
    routes = ui_delivery_contracts(plan.structured_sections, minecraft_version="26.2")
    endpoints = presentation_endpoints(routes, ["resources_and_ui.assets[0]", "resources_and_ui.assets[1]"],
                                      package_name="proof")
    records = [{"record_ref": "resources_and_ui.assets[0]", "record": {"kind": "ui"}},
               {"record_ref": "resources_and_ui.assets[1]", "record": {"kind": "screen_contract"}}]
    spec = {"side": "CLIENT", "target_path": "src/client/java/proof/ViewOwner.java",
            "bindings": {"minecraft_version": "26.2",
            "source_presentation_entrypoint": "proof.ViewOwner",
            "source_platform_records_json": json.dumps(records),
            "source_presentation_delivery_json": json.dumps(endpoints)}}
    getter = {row["recipient"]: row["getter"] for row in endpoints}
    classes = {row["recipient"]: row["class_name"] for row in endpoints}
    source = """package proof;
public final class ViewOwner {
 public void onInitializeClient() {
   ClientHooks.register(GaugeScreen::new);
   ClientHooks.register(ReadoutScreen::new);
 }
 private static class GaugeScreen {
   void render(GuiGraphics gui) { gui.drawString(font, String.valueOf(proof.AuthoredNetworkClient.%s()), 0,0,0); }
 }
 private static class ReadoutScreen {
   void render(GuiGraphics gui) { gui.drawString(font, String.valueOf(proof.AuthoredNetworkClient.%s()), 0,0,0); }
 }
}""" % (getter["GaugeScreen"], getter["ReadoutScreen"])
    source = source.replace("GaugeScreen", classes["GaugeScreen"]).replace("ReadoutScreen", classes["ReadoutScreen"])
    assert_canonical_java_target(source, spec)
    with pytest.raises(ValueError, match="SOURCE_UI_DELIVERY_RENDER_REQUIRED: ReadoutScreen:pressure"):
        assert_canonical_java_target(source.replace("proof.AuthoredNetworkClient." + getter["ReadoutScreen"] + "()", '"fake"'), spec)
    with pytest.raises(ValueError, match="SOURCE_UI_DELIVERY_RENDER_REQUIRED: ReadoutScreen:pressure"):
        assert_canonical_java_target(source.replace(getter["ReadoutScreen"], getter["GaugeScreen"]), spec)
    with pytest.raises(ValueError, match="SOURCE_UI_DELIVERY_RENDER_REQUIRED: ReadoutScreen:pressure"):
        assert_canonical_java_target(source.replace("ClientHooks.register(" + classes["ReadoutScreen"] + "::new);", ""), spec)


def test_named_route_is_attached_to_actual_presentation_job():
    from minecraft_mod_ai.authored_feature_implementation import compile_request_feature_jobs
    from minecraft_mod_ai.task_template_catalog import canonical_specification_input
    plan = fixture(mixed=True)
    adapter = host_target("26.2")
    modules, jobs = compile_request_feature_jobs(plan, adapter=adapter, mod_id="proofmod",
        package_name="proof", content_modules=(), content_jobs=(), platform_work=source_platform_work(plan, adapter),
        runtime_source_paths=["src/client/java/proof/AuthoredNetworkClient.java",
                              "src/main/java/proof/AuthoredNetworkSync.java",
                              "src/main/java/proof/AuthoredStateSyncPayload.java"])
    specs = [canonical_specification_input(job.canonical_leaf, job.deterministic_inputs["_canonical_inputs"]) for job in jobs]
    common = next(spec for spec in specs if spec["side"] == "COMMON")
    client = next(spec for spec in specs if spec["side"] == "CLIENT")
    common_routes = json.loads(common["bindings"]["source_ui_delivery_routes_json"])
    endpoints = json.loads(client["bindings"]["source_presentation_delivery_json"])
    route, = common_routes.values()
    assert route["common_recipients"] == ["BackendService"]
    assert {row["recipient"] for row in endpoints} == {"GaugeScreen", "ReadoutScreen"}
    assert all(row["route_id"] == route["route_id"] for row in endpoints)


def test_emitted_java_sends_to_correct_player_and_all_receivers(tmp_path):
    """Exercise actual generated transport members with Gson and a simulated Fabric channel.

    Not a real Minecraft runtime certificate. The fake channel passes the exact
    serialized bytes to each simulated client. Java executes generated code.
    """
    import os
    import shutil
    import subprocess
    from pathlib import Path
    from minecraft_mod_ai.source_ui_delivery_java import render_ui_delivery_members
    jar = os.environ.get("MMM_UI_TEST_GSON_JAR")
    if not jar or not Path(jar).is_file() or not shutil.which("javac") or not shutil.which("java"):
        pytest.skip("Java and an explicit Gson test jar are required")
    routes = ui_delivery_contracts(fixture().structured_sections, minecraft_version="26.2")
    ui = render_ui_delivery_members(routes)
    route, = routes.values()
    getters = [r["getters"]["pressure"] for r in route["recipients"]]
    code = """import com.google.gson.*;
import java.util.*;
import java.nio.charset.StandardCharsets;
public class UiTransportTest {
    static void check(boolean value) { if (!value) throw new AssertionError(); }
    static final class ServerPlayer {
        final UUID id = UUID.randomUUID();
        UUID getUUID() { return id; }
    }
    static final class AuthoredStateModel {
        static final Map<String,Long> pressure = new HashMap<>();
        static long readState_pressure(Map<String,Object> ctx) { return pressure.get((String)ctx.get("player")); }
    }
    record AuthoredStateSyncPayload(String json) {}
    static final class ServerPlayNetworking {
        static final Map<ServerPlayer,List<String>> packets = new HashMap<>();
        static void send(ServerPlayer p, AuthoredStateSyncPayload payload) {
            packets.computeIfAbsent(p, ignored -> new ArrayList<>()).add(payload.json());
        }
        static int count(ServerPlayer p) { return packets.getOrDefault(p,List.of()).size(); }
        static JsonObject latest(ServerPlayer p) {
            return JsonParser.parseString(packets.get(p).getLast()).getAsJsonObject();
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
    public static void main(String[] args) {
        ServerPlayer a = new ServerPlayer(), b = new ServerPlayer();
        AuthoredStateModel.pressure.put(a.id.toString(), 9007199254740993L);
        AuthoredStateModel.pressure.put(b.id.toString(), 12L);
        check(ClientA.GETTER0() == null);
        check(ClientB.GETTER1() == null);
        Server.syncUi(a,true); Server.syncUi(b,true);
        check(ServerPlayNetworking.count(a) == 1 && ServerPlayNetworking.count(b) == 1);
        ClientA.receiveUi(ServerPlayNetworking.latest(a));
        ClientB.receiveUi(ServerPlayNetworking.latest(b));
        check(ClientA.GETTER0().toString().equals("9007199254740993"));
        check(ClientA.GETTER1().toString().equals("9007199254740993"));
        check(ClientB.GETTER0().toString().equals("12"));
        check(ClientB.GETTER1().toString().equals("12"));
        Server.syncUi(a,false); Server.syncUi(b,false);
        check(ServerPlayNetworking.count(a) == 1 && ServerPlayNetworking.count(b) == 1);
        AuthoredStateModel.pressure.put(a.id.toString(), 73L);
        Server.syncUi(a,false); Server.syncUi(b,false);
        check(ServerPlayNetworking.count(a) == 2 && ServerPlayNetworking.count(b) == 1);
        ClientA.receiveUi(ServerPlayNetworking.latest(a));
        check(ClientA.GETTER0().toString().equals("73"));
        check(ClientA.GETTER1().toString().equals("73"));
        check(ClientB.GETTER1().toString().equals("12"));
        JsonObject bad = ServerPlayNetworking.latest(a);
        bad.getAsJsonObject("__mmm_ui_values").addProperty("pressure", "not a number");
        ClientA.receiveUi(bad);
        check(ClientA.GETTER0().toString().equals("73"));
        ClientA.clearUi();
        check(ClientA.GETTER0() == null && ClientA.GETTER1() == null);
        check(ClientB.GETTER1().toString().equals("12"));
    }
}
"""
    code = code.replace("GETTER0", getters[0]).replace("GETTER1", getters[1])
    path = tmp_path / "UiTransportTest.java"
    path.write_text(code, encoding="utf-8")
    subprocess.run(["javac", "-cp", jar, "-encoding", "UTF-8", "-d", str(tmp_path), str(path)],
                   check=True, capture_output=True, text=True, timeout=60)
    subprocess.run(["java", "-cp", str(tmp_path) + os.pathsep + jar, "UiTransportTest"],
                   check=True, capture_output=True, text=True, timeout=30)


def test_semantic_recipient_binding_uses_existing_client_work_not_name_suffix(monkeypatch):
    from minecraft_mod_ai.source_ui_delivery import author_ui_recipient_bindings, plan_ui_delivery_contracts, RECIPIENT_BINDING_KEY
    from minecraft_mod_ai.source_platform_partitions import PARTITION_KEY, record_digest
    from types import SimpleNamespace
    plan = fixture(mixed=True)
    assets = plan.structured_sections["resources_and_ui"]["specification"]["assets"]
    assets[:] = [{"kind": "registry", "purpose": "Build common data; show both device views",
                  "production_owner": "BackendService", "source_requirement_id": assets[0]["source_requirement_id"]}]
    plan = replace(plan, content_design={PARTITION_KEY: {
        "resources_and_ui.assets[0]": {"record_sha256": record_digest(assets[0]), "routes": ["COMMON", "CLIENT"]}}})
    calls = []
    def choose(router, role, messages, **kwargs):
        calls.append(json.loads(messages[-1]["content"]))
        return {"recipient0": "resources_and_ui.assets[0]",
                "recipient1": "resources_and_ui.assets[0]",
                "recipient2": "common"}
    monkeypatch.setattr("minecraft_mod_ai.fixed_template_generation.generate_fixed_template_value", choose)
    router = SimpleNamespace(generate_text=lambda: None)
    result = author_ui_recipient_bindings(router, plan)
    assert len(calls) == 1
    assert author_ui_recipient_bindings(router, plan, prior=result) == result
    assert len(calls) == 1
    plan = replace(plan, content_design={**plan.content_design, RECIPIENT_BINDING_KEY: result})
    route, = plan_ui_delivery_contracts(plan, minecraft_version="26.2").values()
    assert route["common_recipients"] == ["BackendService"]
    assert {item["recipient"] for item in route["recipients"]} == {"GaugeScreen", "ReadoutScreen"}
    assert len({item["class_name"] for item in route["recipients"]}) == 2
