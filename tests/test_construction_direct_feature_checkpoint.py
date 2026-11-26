"""Historical feature entrypoint cannot re-enable raw Java generation."""
import pytest

from minecraft_mod_ai import construction_direct_writer as writer
from minecraft_mod_ai import construction_host_source


def test_retired_direct_mode_is_never_eligible():
    assert not writer.eligible({"request_feature_entrypoint": True}, {},
                               [{"behavior_id": "b", "intent": "register"}])


def test_direct_entrypoint_routes_to_checked_host_compiler(tmp_path, monkeypatch):
    old = tmp_path / ".mmm" / "construction_direct"
    old.mkdir(parents=True)
    (old / "old.json").write_text('{"members":{"b":"unsafe old source"}}')
    class Router:
        def generate_java_source(self, *args, **kwargs):
            pytest.fail("retired raw author was called")
    router = Router()
    spec = {"target_path": "src/main/java/demo/Feature.java"}
    context = {"project_root": str(tmp_path)}
    behavior = [{"behavior_id": "b", "intent": "register"}]
    sources = [{"path": "src/main/java/demo/Other.java"}]
    calls = []
    def host(actual_router, actual_spec, actual_context, **kwargs):
        calls.append((actual_router, actual_spec, actual_context, kwargs))
        return "checked host output"
    monkeypatch.setattr(construction_host_source, "compose_host_java_source", host)
    assert writer.compose_feature(router, spec, context, behavior, package="demo",
        name="Feature", owner="demo.Feature", source_context=sources) == "checked host output"
    assert calls == [(router, spec, context, {"package": "demo", "name": "Feature",
        "owner": "demo.Feature", "behaviors": behavior, "source_context": sources})]
    assert (old / "old.json").read_text() == '{"members":{"b":"unsafe old source"}}'
