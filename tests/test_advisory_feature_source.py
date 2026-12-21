from types import SimpleNamespace
from unittest.mock import Mock

from minecraft_mod_ai import construction_file_author as author


def test_direct_author_does_not_require_planned_registration(monkeypatch, tmp_path):
    spec = {"target_path": "src/main/java/demo/Feature.java", "requirement": "Add a compass marker.",
            "bindings": {"request_feature_entrypoint": True,
                         "construction_behaviors_json": '[{"behavior_id":"plan_only"}]',
                         "source_ui_callbacks_json": '[{"action_id":"plan_only"}]'}}
    source = "package demo; public final class Feature implements ModInitializer { public void onInitialize() { register(); } private void register() { Marker.install(); } }"
    router = SimpleNamespace(generate_structured_data=Mock(return_value={"source": source}))
    verifier = Mock()
    monkeypatch.setattr(author, "_verify_full_source", verifier)
    monkeypatch.setattr(author, "_evidence", lambda *a, **k: {})
    monkeypatch.setattr(author, "_read_materialized_context", lambda *a, **k: [])
    result = author.compose_direct_feature_source(
        router, spec, {"project_root": tmp_path, "target": {"loader": "fabric"}},
        package="demo", name="Feature", original_requests=["Add a compass marker."],
    )
    assert result.strip() == source
    checked = verifier.call_args.args[1]["bindings"]
    assert checked["request_feature_entrypoint"]
    assert "construction_behaviors_json" not in checked
    assert "source_ui_callbacks_json" not in checked
    assert "Add a compass marker." in str(router.generate_structured_data.call_args)
    assert "plan_only" not in str(router.generate_structured_data.call_args)


def test_direct_author_corrects_real_compiler_feedback(monkeypatch, tmp_path):
    spec = {"target_path": "src/main/java/demo/Feature.java", "requirement": "Toggle a lantern.",
            "bindings": {"request_feature_entrypoint": True}}
    candidate = "package demo; public final class Feature { }"
    corrected = "package demo; public final class Feature implements ModInitializer { public void onInitialize() { Lantern.install(); } }"
    router = SimpleNamespace(generate_structured_data=Mock(side_effect=[
        {"source": candidate}, {"source": corrected}]))
    verifier = Mock(side_effect=[ValueError("cannot find symbol BadCallback"), None])
    monkeypatch.setattr(author, "_verify_full_source", verifier)
    monkeypatch.setattr(author, "_evidence", lambda *a, **k: {})
    monkeypatch.setattr(author, "_read_materialized_context", lambda *a, **k: [])

    result = author.compose_direct_feature_source(
        router, spec, {"project_root": tmp_path, "target": {"loader": "fabric"}},
        package="demo", name="Feature", original_requests=["Let players toggle a lantern."],
    )

    assert result.strip() == corrected
    assert "cannot find symbol BadCallback" in str(router.generate_structured_data.call_args)
    from minecraft_mod_ai.construction_coverage import record_constructed_requirement
    import hashlib
    spec["bindings"]["construction_behaviors_json"] = '[{"behavior_id":"not_a_required_method"}]'
    assert record_constructed_requirement(
        tmp_path, spec, result, materialized_sha256=hashlib.sha256(result.encode()).hexdigest()
    ) is None
