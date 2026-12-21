import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from minecraft_mod_ai import construction_file_author as author
from minecraft_mod_ai.construction_context import java_source_units
from minecraft_mod_ai.construction_coverage import record_constructed_requirement
from minecraft_mod_ai.construction_generation import compose


def test_direct_author_does_not_require_planned_registration(monkeypatch, tmp_path):
    spec = {"target_path": "src/main/java/demo/Feature.java", "language": "java",
            "requirement": "Add a compass marker.",
            "bindings": {"request_feature_entrypoint": True,
                         "original_request": "Show my destination.",
                         "source_platform_records_json": '[{"record":{"kind":"plan_only"}}]',
                         "content_owner_classes_json": '[{"registry_path":"waypoint"}]',
                         "construction_behaviors_json": '[{"behavior_id":"plan_only"}]',
                         "source_ui_callbacks_json": '[{"action_id":"plan_only"}]'}}
    router = SimpleNamespace(generate_structured_data=Mock(return_value={
        "initializer_body": "register();", "members": "private void register() { Marker.install(); }"}))
    verifier = Mock()
    monkeypatch.setattr(author, "_verify_full_source", verifier)
    api = java_source_units(
        "package demo; public class Marker {public static final int FLAG = 73; "
        "public static void install() { internal(); } private static void internal() {} }"
    )
    result = compose(router, spec, construction_context={
        "project_root": tmp_path, "target": {"loader": "fabric"},
        "symbols": {}, "prerequisite_hashes": {}, "source_pages": {"Marker.java": api},
    })
    assert "public final class Feature implements net.fabricmc.api.ModInitializer" in result
    assert "void onInitialize() {\nregister();" in result
    assert "private void register() { Marker.install(); }" in result
    assert verifier.call_args.args[0] == result
    checked = verifier.call_args.args[1]["bindings"]
    assert checked["request_feature_entrypoint"]
    assert "construction_behaviors_json" not in checked
    assert "source_ui_callbacks_json" not in checked
    payload = json.loads(router.generate_structured_data.call_args.args[1][1]["content"])
    assert payload["requested_gameplay"] == "Show my destination."
    assert payload["implementation_focus_advisory"] == "Add a compass marker."
    assert payload["project_content"] == ["waypoint"]
    assert payload["project_dependencies"] == [
        "demo.Marker :: static int FLAG", "demo.Marker :: public static void install()",
    ]
    assert "plan_only" not in str(router.generate_structured_data.call_args)


def test_direct_author_corrects_real_compiler_feedback(monkeypatch, tmp_path):
    spec = {"target_path": "src/main/java/demo/Feature.java", "requirement": "Toggle a lantern.",
            "bindings": {"request_feature_entrypoint": True}}
    router = SimpleNamespace(generate_structured_data=Mock(side_effect=[
        {"initializer_body": "BadCallback.install();", "members": ""},
        {"initializer_body": "Lantern.install();", "members": ""}]))
    router.input_context_accounting = Mock(return_value=SimpleNamespace(
        context_tokens=8192, remaining_tokens=7600))
    member = {"name": "install", "parameters": [], "return_type": "void", "static": True}
    monkeypatch.setattr(author, "_diagnostic_api_evidence", lambda *args, **kwargs: [
        {"verified_class": f"demo.Api{i}", "members": [member]} for i in range(5000)
    ])
    verifier = Mock(side_effect=[ValueError("cannot find symbol BadCallback"), None])
    monkeypatch.setattr(author, "_verify_full_source", verifier)

    result = author.compose_direct_feature_source(
        router, spec, {"project_root": tmp_path, "target": {"loader": "fabric"}},
        package="demo", name="Feature", original_requests=["Let players toggle a lantern."],
    )

    assert "Lantern.install();" in result and "BadCallback" not in result
    messages = router.generate_structured_data.call_args.args[1]
    assert len(messages) == 2
    assert len(messages[1]["content"].encode()) < 4096
    payload = json.loads(messages[1]["content"])
    assert payload["candidate"] == verifier.call_args_list[0].args[0]
    assert payload["compiler_feedback"] == ["cannot find symbol BadCallback"]
    assert payload["target_signatures"][0] == "demo.Api0 :: static void install()"
    spec["bindings"].update(
        parent_requirement_id="lights",
        construction_behaviors_json='[{"requirement_id":"lights","behavior_id":"toggle"}]',
    )
    receipt = record_constructed_requirement(
        tmp_path, spec, result, materialized_sha256=hashlib.sha256(result.encode()).hexdigest()
    )
    observed = json.loads(Path(receipt).read_text(encoding="utf-8"))
    assert observed["status"] == "RUNTIME_UNVERIFIED"
    assert observed["behaviors"][0]["runtime_status"] == "NOT_OBSERVED"


def test_live_token_count_retains_late_callbacks_only_when_output_still_fits():
    from minecraft_mod_ai.direct_feature_source import feature_messages

    callbacks = [f"demo.api.Callback{i}.register: (demo.api.Player) -> void" for i in range(140)]
    task = {"requested_gameplay": "Grow crops and cook."}

    def pack(remaining):
        router = SimpleNamespace(input_context_accounting=Mock(side_effect=[
            SimpleNamespace(context_tokens=8192, remaining_tokens=7600),
            SimpleNamespace(context_tokens=8192, remaining_tokens=remaining),
        ]))
        result = feature_messages(router, "Write one unit", task, {}, [], [], callbacks, None, guard=2048)
        body = json.loads(result[1]["content"])
        assert body["requested_gameplay"] == task["requested_gameplay"]
        return body["fabric_callbacks"]

    assert pack(5000) == callbacks
    dense = pack(900)
    assert dense and len(dense) < len(callbacks) and dense == callbacks[:len(dense)]


def test_client_repairs_only_failed_members_and_recomputes_imports(tmp_path):
    from minecraft_mod_ai.construction_file_api_evidence import FileAPIEvidence
    from minecraft_mod_ai.feature_java_unit import author_unit

    target = "src/client/java/demo/Lights.java"
    task = {"package": "demo", "class": "Lights", "initializer": "ClientModInitializer"}
    index = FileAPIEvidence({}, target_path=target, owner="demo.Lights")
    preserved = 'private String label() { return "조명"; }'
    responses = []

    def generate(role, messages, *, data_name, parameters):
        payload = json.loads(messages[1]["content"])
        if not responses:
            assert list(parameters["properties"]) == ["initializer_body", "members"]
            return {"initializer_body": "OldLamp.on();\nOldLamp.on();", "members":
                    preserved + "\nprivate int shade() { return Palette.missing(); }"}
        fields = payload["repair_regions"]
        assert len(fields) == 2
        assert list(parameters["properties"]) == list(fields)
        assert "Other" not in str(payload["compiler_feedback"])
        return {key: ("NewLamp.on();" if "onInitializeClient" in info["signature"]
                      else "return 7;") for key, info in fields.items()}

    def verify(source):
        responses.append(source)
        if len(responses) == 1:
            assert "import library.OldLamp;" in source
            lines = [i for i, line in enumerate(source.splitlines(), 1)
                     if "OldLamp.on()" in line or "Palette.missing" in line]
            assert len(lines) == 3
            raise ValueError("JAVA_PROJECT_ANALYSIS_FAILED: path/OtherLights.java:6: error: Other\n" +
                             "\n".join(f"path/Lights.java:{i}: error: cannot find symbol" for i in lines))

    project = ["library.OldLamp :: void on()", "library.NewLamp :: void on()"]
    result = author_unit(SimpleNamespace(generate_structured_data=generate), task, project,
                         [], [], index, verify, lambda *_: [], 2048)
    assert result == responses[1] and len(responses) == 2
    assert preserved in result and "return 7;" in result
    assert "import library.NewLamp;" in result and "OldLamp" not in result
    assert "implements net.fabricmc.api.ClientModInitializer" in result


def test_repair_evidence_exposes_receiver_alternatives_and_negative_facts():
    from minecraft_mod_ai.direct_feature_source import _repair_signatures

    owner = "demo.Motion"
    symbols = {owner: {"kind": "CLASS", "owner": owner, "name": "Motion", "access": 1}}
    for name in [*(f"apply{i}" for i in range(40)), "readElapsedTime", "getTimeInternal"]:
        symbols[owner + "#" + name] = {
            "kind": "METHOD", "name": name, "owner": owner, "parameters": [],
            "return_type": "long", "access": 2 if name == "getTimeInternal" else 1}
    records = author._diagnostic_api_evidence(
        {"symbols": symbols}, "package test; import demo.Motion; class A { Motion m; }",
        "cannot find symbol\n symbol: method getTime()\n location: variable m of type Motion")
    rows = list(_repair_signatures(records))
    assert rows[:2] == ["demo.Motion :: unavailable getTime", "demo.Motion :: long readElapsedTime()"]
    assert "getTimeInternal" not in str(rows)
