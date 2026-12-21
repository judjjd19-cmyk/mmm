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
    source = "package demo; public final class Feature implements ModInitializer { public void onInitialize() { register(); } private void register() { Marker.install(); } }"
    router = SimpleNamespace(generate_structured_data=Mock(return_value={"source": source}))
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
    assert result.strip() == source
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
    candidate = "package demo; public final class Feature { }"
    corrected = "package demo; public final class Feature implements ModInitializer { public void onInitialize() { Lantern.install(); } }"
    router = SimpleNamespace(generate_structured_data=Mock(side_effect=[
        {"source": candidate}, {"source": corrected}]))
    router.input_context_accounting = Mock(return_value=SimpleNamespace(
        context_tokens=8192, remaining_tokens=7600))
    member = {"name": "install", "parameters": [], "return_type": "void", "static": True}
    monkeypatch.setattr(author, "_diagnostic_api_evidence", lambda *args: [
        {"verified_class": f"demo.Api{i}", "members": [member]} for i in range(5000)
    ])
    verifier = Mock(side_effect=[ValueError("cannot find symbol BadCallback"), None])
    monkeypatch.setattr(author, "_verify_full_source", verifier)

    result = author.compose_direct_feature_source(
        router, spec, {"project_root": tmp_path, "target": {"loader": "fabric"}},
        package="demo", name="Feature", original_requests=["Let players toggle a lantern."],
    )

    assert result.strip() == corrected
    messages = router.generate_structured_data.call_args.args[1]
    assert len(messages) == 2
    assert len(messages[1]["content"].encode()) < 4096
    payload = json.loads(messages[1]["content"])
    assert payload["candidate"] == candidate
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
