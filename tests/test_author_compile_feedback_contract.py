"""The author receives exact compiler evidence, not a failing line detached from its owner."""
import json
import os
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from minecraft_mod_ai.construction_context import java_source_units
from minecraft_mod_ai.construction_source_symbols import (
    inspected_project_source_symbols,
)


def test_source_field_and_zero_argument_method_are_distinct_declarations():
    path = "src/client/java/demo/Network.java"
    src = ("package demo; public class Network { "
           "private static int snapshot = 1; public static int snapshot() { return snapshot; } }")
    rows = java_source_units(src, path=path)
    symbols, rejected = inspected_project_source_symbols({path: rows}, {})
    assert not rejected
    assert symbols["demo.Network#snapshot"]["kind"] == "FIELD"
    assert symbols["demo.Network#snapshot()"]["kind"] == "METHOD"


def test_true_duplicate_method_remains_invalid():
    path = "src/main/java/demo/Network.java"
    src = ("package demo; public class Network { "
           "public int duplicate() { return 1; } public int duplicate() { return 2; } }")
    with pytest.raises(ValueError, match="CONSTRUCTION_DUPLICATE_SOURCE_SIGNATURE"):
        inspected_project_source_symbols({path: java_source_units(src, path=path)}, {})


@pytest.mark.skipif(not shutil.which("javac") and (os.name == "nt" or not shutil.which("java")),
                    reason="real JDK compiler required")
def test_real_javac_feedback_keeps_full_source_and_escalates_stalled_fragment(monkeypatch, tmp_path):
    from minecraft_mod_ai import construction_file_author as author
    from minecraft_mod_ai import java_lsp

    javac = shutil.which("javac")
    if javac:
        home = Path(javac).resolve().parent.parent
        import subprocess
        major = int(subprocess.check_output([javac, "-version"], text=True).split()[-1].split(".")[0])
    else:
        # Distribution provides the real JDK compiler module but not the launcher.
        home = tmp_path / "jdk"
        wrapper = home / "bin/javac"
        wrapper.parent.mkdir(parents=True)
        # The JRE image has no ct.sym, so its compiler module cannot accept
        # --release even for its own version. Keep the native compiler and
        # assert the requested release equals that runtime in this local fixture.
        import subprocess
        import sys
        probe = subprocess.check_output([shutil.which("java"), "-m",
            "jdk.compiler/com.sun.tools.javac.Main", "-version"], text=True)
        runtime_major = probe.split()[-1].split(".")[0]
        wrapper.write_text(
            f"#!{sys.executable}\nimport os, sys\na=sys.argv[1:]\n"
            f"if '--release' in a:\n i=a.index('--release'); assert a[i+1]=={runtime_major!r}; del a[i:i+2]\n"
            f"os.execv({shutil.which('java')!r}, [{shutil.which('java')!r}, '-m', "
            "'jdk.compiler/com.sun.tools.javac.Main', *a])\n")
        wrapper.chmod(0o755)
        import subprocess
        probe = subprocess.check_output([str(wrapper), "-version"], text=True)
        major = int(probe.split()[-1].split(".")[0])
    monkeypatch.setattr(java_lsp, "_resolve_project_java_home", lambda *_args, **_kwargs: home)
    root = tmp_path / "project"
    paths = {
        "src/main/java/net/fabricmc/api/ModInitializer.java":
            "package net.fabricmc.api; public interface ModInitializer { void onInitialize(); }",
        "src/main/java/demo/Dependency.java":
            "package demo; public class Dependency { public static int value(){return 7;} }",
    }
    import hashlib
    records = []
    for path, source in paths.items():
        file = root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(source)
        records.append({"path": path, "sha256": hashlib.sha256(source.encode()).hexdigest(),
                        "authority": "materialized_prerequisite_source"})

    calls = []
    bad = "public int measure() {\n    return 1;\n    return Dependency.value();\n}"
    preserved = "public int independent() { return 11; }"
    fixed = "public int measure() {\n    return Dependency.value();\n}"
    def generate(role, messages, **kwargs):
        payload = json.loads(messages[1]["content"])
        calls.append(payload)
        if len(calls) == 1:
            return {"initializer_body": "", "members": bad + "\n" + preserved}
        evidence = payload["compiler_context"]
        assert evidence["compiled_source"].endswith("}\n")
        assert bad in evidence["compiled_source"] and preserved in evidence["compiled_source"]
        assert "error: unreachable statement" in evidence["diagnostic"]
        assert "return Dependency.value();" in evidence["diagnostic"]
        assert evidence["target_path"] == "src/main/java/demo/Feature.java"
        assert any(row["path"].endswith("Dependency.java") for row in evidence["dependencies"])
        assert any("demo.Dependency :: public static int value()" in row
                   for row in evidence["dependency_signatures"])
        if len(calls) == 2:
            assert payload["repair_regions"]
            return {k: item["code"] for k, item in payload["repair_regions"].items()}
        assert len(calls) == 3 and "repair_regions" not in payload
        return {"initializer_body": "", "members": fixed + "\n" + preserved}
    spec = {"target_path": "src/main/java/demo/Feature.java", "requirement": "Measure.",
            "bindings": {"request_feature_entrypoint": True}, "side": "COMMON"}
    context = {"target": {"java_version": major}, "project_root": root, "symbols": {},
               "java_classpath": [str(root)],
               "source_pages": {path: java_source_units(src, path=path) for path, src in paths.items()}}
    result = author.compose_direct_feature_source(SimpleNamespace(generate_structured_data=generate),
        spec, context, package="demo", name="Feature", original_requests=["Measure."], source_context=records)
    assert len(calls) == 3 and fixed in result and preserved in result
    assert not (root/spec["target_path"]).exists()
    assert all((root/path).read_text() == src for path,src in paths.items())


def test_terminal_artifact_failure_keeps_exact_compiler_evidence(monkeypatch):
    import minecraft_mod_ai.root_cause_trace as trace
    from minecraft_mod_ai.artifact_graph_executor import _artifact_failure_evidence
    from minecraft_mod_ai.construction_project_compile import JavaCompilationFailure

    reports = []
    monkeypatch.setattr(trace, "emit_root_cause", lambda *args, **kwargs: reports.append(kwargs))
    target = "src/main/java/demo/Feature.java"
    exact = "package demo; public class Feature {}"
    diagnostic = "/tmp/sources/" + target + ":1: error: example\n" + "x" * 16000
    failure = JavaCompilationFailure(diagnostic, source=exact,
                                     target_path=target, companions={})
    job = SimpleNamespace(job_id="failed", owner_module="feature", target_path=target)
    try:
        raise ValueError("JAVA_REPAIR_NO_PROGRESS") from failure
    except ValueError as outer:
        _artifact_failure_evidence(job, outer, stage="generation", validated={"existing"},
                                   dependency_ids={"failed": {"existing"}})
    details = reports[0]["details"]
    assert details["validated_job_ids"] == ["existing"]
    assert details["compiler_context"]["diagnostic"] == diagnostic
    assert details["compiler_context"]["compiled_source"] == exact
    assert details["compiler_context"]["target_path"] == target


def test_companion_failure_is_not_reauthored_under_the_wrong_owner():
    from minecraft_mod_ai.construction_file_api_evidence import FileAPIEvidence
    from minecraft_mod_ai.construction_project_compile import JavaCompilationFailure
    from minecraft_mod_ai.feature_java_unit import author_unit

    target = "src/main/java/demo/Feature.java"
    companion = "src/main/java/other/Feature.java"
    calls = []
    def generate(*_args, **_kwargs):
        calls.append(1)
        return {"initializer_body": "start();", "members": "void start() {}"}
    def verify(source):
        raise JavaCompilationFailure("/tmp/sources/" + companion + ":1: error: bad source",
            source=source, target_path=target, companions={companion: "bad"})
    task = {"class": "Feature", "package": "demo", "initializer": "ModInitializer"}
    index = FileAPIEvidence({}, target_path=target, owner="demo.Feature")
    with pytest.raises(ValueError, match="bad source"):
        author_unit(SimpleNamespace(generate_structured_data=generate), task, [], [], [],
                    index, verify, lambda *_: [], 2048)
    assert len(calls) == 1


def test_context_capacity_failure_keeps_original_compiler_cause():
    from minecraft_mod_ai.construction_file_api_evidence import FileAPIEvidence
    from minecraft_mod_ai.construction_project_compile import JavaCompilationFailure
    from minecraft_mod_ai.feature_java_unit import author_unit

    target = "src/main/java/demo/Feature.java"
    calls = []
    def generate(*_args, **_kwargs):
        calls.append(1)
        return {"initializer_body": "start();", "members": "void start() {}"}
    def count(_role, messages, **_kwargs):
        payload = json.loads(messages[1]["content"])
        return SimpleNamespace(context_tokens=8192, remaining_tokens=100
                               if payload.get("compiler_context") else 7600)
    def verify(source):
        line = next(i for i, value in enumerate(source.splitlines(), 1) if "start();" in value)
        raise JavaCompilationFailure(f"/tmp/sources/{target}:{line}: error: bad statement",
            source=source, target_path=target, companions={})
    task = {"class": "Feature", "package": "demo", "initializer": "ModInitializer"}
    index = FileAPIEvidence({}, target_path=target, owner="demo.Feature")
    router = SimpleNamespace(generate_structured_data=generate, input_context_accounting=count)
    with pytest.raises(ValueError, match="JAVA_REPAIR_CONTEXT_CAPACITY") as caught:
        author_unit(router, task, [], [], [], index, verify, lambda *_: [], 2048)
    assert isinstance(caught.value.__cause__, JavaCompilationFailure)
    assert "bad statement" in caught.value.__cause__.diagnostic
    assert len(calls) == 1
