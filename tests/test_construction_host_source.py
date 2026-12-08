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
        if data_name.endswith("_scoped_member_body"):
            return self.member_body(messages, data_name)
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

    def member_body(self, messages, data_name):
        if self.forbidden:
            raise AssertionError("Accepted compilation unit must be checkpointed")
        self.calls.append(data_name)
        return {"implementation": "return true;"}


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


def test_failed_compiler_candidate_resumes_at_member_without_replaying_rejected_repair(tmp_path, monkeypatch):
    from minecraft_mod_ai.construction_journal import JournaledConstructionRouter

    monkeypatch.setattr(
        "minecraft_mod_ai.construction_implementation.construction_implementation_fingerprint",
        lambda: "host-source-test-fingerprint")
    monkeypatch.setattr("minecraft_mod_ai.construction_file_author._evidence",
                        lambda *args, **kwargs: {"class_members": []})
    monkeypatch.setattr("minecraft_mod_ai.construction_file_author._read_materialized_context",
                        lambda *args, **kwargs: [])
    monkeypatch.setattr("minecraft_mod_ai.construction_coverage.record_authored_source_calls",
                        lambda *args, **kwargs: None)

    def compiler(source, *args, **kwargs):
        if "return true;" not in source:
            line = next(i for i, text in enumerate(source.splitlines(), 1) if "return " in text)
            raise RuntimeError(f"Bridge.java:{line}: error: cannot find symbol")

    monkeypatch.setattr("minecraft_mod_ai.construction_file_author._verify_full_source", compiler)
    context = {**_context(tmp_path), "feature_work_order": {
        "acceptance": {"max_compiler_repair_attempts": 1}}}

    class BrokenRouter(Router):
        def member_body(self, messages, data_name):
            self.calls.append(data_name)
            body = "return missing;" if data_name.startswith("submit_") else "return stillMissing;"
            return {"implementation": body}

    first = BrokenRouter()
    with pytest.raises(RuntimeError, match="cannot find symbol"):
        compose_host_java_source(JournaledConstructionRouter(first, tmp_path, SPEC, context),
            SPEC, context, package="example", name="Bridge", owner="example.Bridge")
    assert not list((tmp_path / ".mmm/construction_host_files").glob("*.json"))

    class RepairOnlyRouter(Router):
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            assert data_name.startswith("repair_compiler_member_")
            return self.member_body(messages, data_name)

        def member_body(self, messages, data_name):
            assert data_name.startswith("repair_compiler_member_")
            self.calls.append(data_name)
            task = next(json.loads(m["content"]) for m in messages if m["role"] == "user")
            assert "return stillMissing;" in task["current_member"]
            assert "cannot find symbol" in task["javac_diagnostic"]
            return {"implementation": "return true;"}

    second = RepairOnlyRouter()
    output = compose_host_java_source(
        JournaledConstructionRouter(second, tmp_path, SPEC, context),
        SPEC, context, package="example", name="Bridge", owner="example.Bridge")
    assert "return true;" in output
    assert len(second.calls) == 1
    assert not list((tmp_path / ".mmm/construction_host_candidates").glob("*.json"))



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


def test_javac_repairs_each_rejected_member_with_its_complete_diagnostics(tmp_path, monkeypatch):
    import shutil
    import subprocess

    compiler = shutil.which("javac")
    command = [compiler] if compiler else ["java", "-m", "jdk.compiler/com.sun.tools.javac.Main"]
    if not compiler and (not shutil.which("java") or
            "jdk.compiler@" not in subprocess.check_output(["java", "--list-modules"], text=True)):
        pytest.skip("Requires javac")

    source = """package example;
public class Bridge {
    public int first() {
        return missingLeft + missingRight;
    }
    public int untouched() { return 17; }
    public int second() {
        return badX + badY + badZ;
    }
}
"""
    def verify(candidate, *args, **kwargs):
        target = tmp_path / "Bridge.java"
        target.write_text(candidate)
        result = subprocess.run([*command, "-d", str(tmp_path), str(target)],
                                capture_output=True, text=True, timeout=30)
        if result.returncode:
            raise ValueError("JAVA_PROJECT_ANALYSIS_FAILED: " + result.stderr)

    monkeypatch.setattr("minecraft_mod_ai.construction_file_author._evidence", lambda *a, **kw: {})
    monkeypatch.setattr("minecraft_mod_ai.incremental_java_pipeline.compose_source", lambda *a, **kw: source)
    monkeypatch.setattr("minecraft_mod_ai.construction_file_author._verify_full_source", verify)
    monkeypatch.setattr("minecraft_mod_ai.construction_coverage.record_authored_source_calls", lambda *a, **kw: None)
    calls = []
    class ScopedCoder:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            assert data_name.startswith("repair_compiler_member_")
            task = next(json.loads(m["content"]) for m in messages if m["role"] == "user")
            diagnostics = task["javac_diagnostic"]
            calls.append(diagnostics)
            if len(calls) == 1:
                assert diagnostics.count("error:") == 2 and "badX" not in diagnostics
                return {"implementation": "return 12;"}
            assert diagnostics.count("error:") == 3 and "missingLeft" not in diagnostics
            return {"implementation": "return first() + 1;"}

    context = {**_context(tmp_path), "feature_work_order": {
        "acceptance": {"max_compiler_repair_attempts": 1}}}
    repaired = compose_host_java_source(ScopedCoder(), SPEC, context, package="example",
                                        name="Bridge", owner="example.Bridge")
    assert len(calls) == 2
    assert "public int untouched() { return 17; }" in repaired
    assert (tmp_path / "example/Bridge.class").is_file()
