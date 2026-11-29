"""Integration proof for host-assembled Java route and complete-file checkpoint."""
from __future__ import annotations

import json
import pytest

from minecraft_mod_ai.construction_host_source import compose_host_java_source


SPEC = {
    "language": "java",
    "target_path": "src/main/java/example/Bridge.java",
    "requirement": "Implement a Java readiness method.",
    "bindings": {"package_name": "example", "class_name": "Bridge"},
}


class Router:
    def __init__(self, *, forbidden=False):
        self.calls = []
        self.forbidden = forbidden

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        if self.forbidden:
            raise AssertionError("Accepted compilation unit must be checkpointed")
        self.calls.append(data_name)
        from java_plan_fixture import plan_page_response
        plan = plan_page_response(data_name, parameters, units=[
            {"kind": "method", "name": "ready", "purpose": "Return readiness"},
        ])
        if plan is not None:
            return plan
        if data_name == "submit_java_declaration_1":
            return {
                "visibility": "public", "static": False,
                "return_type": "boolean", "type_parameters": "",
                "parameters": [], "throws": [], "annotations": [],
            }
        raise AssertionError(data_name)

    def generate_java_source(self, role, messages, *, data_name, source_frame):
        if self.forbidden:
            raise AssertionError("Accepted compilation unit must be checkpointed")
        self.calls.append(data_name)
        return source_frame["prefix"] + "return true;" + source_frame["suffix"]


def _context(tmp_path):
    return {
        "target": {"loader": "fabric", "minecraft": "26.2", "java_version": 25},
        "project_root": str(tmp_path),
        "prerequisite_hashes": {}, "java_classpath": ["/fake/classpath"],
        "symbols": {}, "source_pages": {},
        "authoring_contract": {}, "binding_pages": {},
    }


def test_compilation_unit_is_host_composed_and_reused(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "minecraft_mod_ai.construction_implementation.construction_implementation_fingerprint",
        lambda: "host-source-test-fingerprint")
    monkeypatch.setattr(
        "minecraft_mod_ai.construction_file_author._evidence",
        lambda *args, **kwargs: {"class_members": []})
    monkeypatch.setattr(
        "minecraft_mod_ai.construction_file_author._read_materialized_context",
        lambda *args, **kwargs: [])
    compiler_calls = []
    monkeypatch.setattr(
        "minecraft_mod_ai.construction_file_author._verify_full_source",
        lambda source, *args, **kwargs: compiler_calls.append(source))
    monkeypatch.setattr(
        "minecraft_mod_ai.construction_coverage.record_authored_source_calls",
        lambda *args, **kwargs: None)
    first = Router()
    output = compose_host_java_source(first, SPEC, _context(tmp_path),
        package="example", name="Bridge", owner="example.Bridge")
    assert output.startswith("package example;\n\npublic class Bridge {")
    assert "public boolean ready()" in output
    assert "return true;" in output
    assert not any("imports" in item for item in first.calls)
    assert len(compiler_calls) == 1
    second = Router(forbidden=True)
    assert compose_host_java_source(second, SPEC, _context(tmp_path),
        package="example", name="Bridge", owner="example.Bridge") == output
    assert len(compiler_calls) == 2


def test_compiler_failure_is_reported_after_one_check(tmp_path, monkeypatch):
    from minecraft_mod_ai import construction_host_source as host

    calls = []
    diagnostic = "Bridge.java:3: error: cannot find symbol"
    source = "package example; public class Bridge { boolean ready() { return missing; } }"

    def compile_source(candidate, *args, **kwargs):
        calls.append(candidate)
        raise RuntimeError(diagnostic)

    monkeypatch.setattr(host, "_verification_boundary", lambda: compile_source)
    monkeypatch.setattr(host, "_build_host_java_prompt", lambda *args, **kwargs: (
        {}, SPEC["requirement"], (), {"materialized_prerequisite_api": [], "inspected_target_api": {},
                                     "host_state_work_order_scope": {}}, ()))
    monkeypatch.setattr("minecraft_mod_ai.first_pass_java_source.compose_first_pass_java",
                        lambda *args, **kwargs: source)
    with pytest.raises(RuntimeError, match="cannot find symbol"):
        compose_host_java_source(Router(forbidden=True), SPEC, _context(tmp_path),
                                 package="example", name="Bridge", owner="example.Bridge")
    assert calls == [source]
    failure, = (tmp_path / ".mmm/construction_host_failures").glob("*.json")
    assert json.loads(failure.read_text())["error"] == diagnostic
    assert not list((tmp_path / ".mmm/construction_host_files").glob("*.json"))


def test_callback_api_evidence_uses_actual_trigger_not_only_feature_title(
    tmp_path, monkeypatch,
):
    monkeypatch.setattr(
        "minecraft_mod_ai.construction_implementation.construction_implementation_fingerprint",
        lambda: "host-callback-trigger-evidence-test")
    captured = []
    def evidence(_context, intent, **_kwargs):
        captured.append(intent)
        return {"class_members": []}
    monkeypatch.setattr("minecraft_mod_ai.construction_file_author._evidence", evidence)
    monkeypatch.setattr(
        "minecraft_mod_ai.construction_file_author._read_materialized_context",
        lambda *a, **kw: [])
    monkeypatch.setattr(
        "minecraft_mod_ai.construction_file_author._verify_full_source",
        lambda *a, **kw: None)
    monkeypatch.setattr(
        "minecraft_mod_ai.construction_coverage.record_authored_source_calls",
        lambda *a, **kw: None)
    compose_host_java_source(
        Router(), SPEC, _context(tmp_path),
        package="example", name="Bridge", owner="example.Bridge",
        behaviors=[{
            "behavior_id": "ship.purchase",
            "intent": "Upgrade ship",
            "trigger": "Player opens trading interface and selects purchase",
            "effects": "Deduct credits and upgrade ship weapons",
        }],
    )
    assert len(captured) == 1
    assert "Player opens trading interface" in captured[0]
    assert "Deduct credits and upgrade ship weapons" in captured[0]
    assert "Upgrade ship" in captured[0]
