"""Requested gameplay must be written even when its implementation is absent."""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from typing import ClassVar

import pytest

from minecraft_mod_ai.first_pass_java_source import compose_first_pass_java


def _fixture():
    behavior = {
        "behavior_id": "new_gameplay", "intent": "Claim an eligible location",
        "trigger": "Player reaches a location and initiates a claim",
        "effects": "Remember the location as claimed",
        "source_quote": "Allow claiming locations",
        "runtime_state_reads": ["eligible locations"],
        "runtime_state_writes": ["claimed locations"],
    }
    spec = {
        "language": "java", "target_path": "src/main/java/example/Feature.java",
        "requirement": behavior["source_quote"], "side": "COMMON",
        "bindings": {"package_name": "example", "class_name": "Feature",
                     "request_feature_entrypoint": True,
                     "construction_behaviors_json": json.dumps([behavior])},
    }
    context = {
        "host_direct_feature_source": True,
        "authoring_contract": {},
        "symbols": {name: {"kind": "CLASS", "owner": name, "access": 1}
                    for name in ["example.GameEvents", "net.fabricmc.api.ModInitializer"]},
    }
    return behavior, spec, context


class SourceCoder:
    """Deterministic model transport; Java planning/rendering remains production code."""

    units: ClassVar = [
        {"kind": "field", "name": "claimed", "purpose": "Store claimed location ids"},
        {"kind": "method", "name": "claim", "purpose": "Record a new eligible location"},
        {"kind": "method", "name": "claimCount", "purpose": "Expose the number of claimed locations"},
    ]

    def __init__(self):
        self.body_tasks = []

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        from java_plan_fixture import plan_page_response
        plan = plan_page_response(data_name, parameters, units=self.units)
        if plan is not None:
            return plan
        if data_name == "submit_java_declaration_1":
            return {"visibility": "private", "static": False, "final": True,
                    "type": "java.util.Set<String>"}
        if data_name.startswith("submit_java_declaration_"):
            index = int(data_name.rsplit("_", 1)[1])
            return {"visibility": "public", "static": False,
                    "return_type": "void" if index == 2 else "int",
                    "type_parameters": "", "parameters": (
                        [{"type": "String", "name": "location"}] if index == 2 else []),
                    "throws": [], "annotations": []}
        if "implementation" in parameters.get("properties", {}):
            return self.scoped_body(messages)
        raise AssertionError("Direct coding entered an existence/proof decision: " + data_name)

    def scoped_body(self, messages):
        task = next(json.loads(row["content"]) for row in messages if row["role"] == "user"
                    and "host_signature" in json.loads(row["content"]))
        self.body_tasks.append(task)
        signature = task["host_signature"]
        if " claimed" in signature:
            body = "new java.util.HashSet<>()"
        elif " claim(" in signature:
            body = "if (location != null && !location.isBlank()) this.claimed.add(location);"
        elif " claimCount(" in signature:
            body = "return this.claimed.size();"
        elif "registerBehavior" in signature:
            body = "example.GameEvents.register(location -> this.claim(location));"
        else:
            raise AssertionError(signature)
        return {"implementation": body}


@pytest.fixture
def scoped_source_transport(monkeypatch):
    """Exercise host scaffolding with its checked member-body transport.

    Typed operation selection is covered separately by the production-entry
    test below; these tests compile and execute the assembled Java scaffold.
    """
    from minecraft_mod_ai.host_java_member_escalation import author_scoped_source_body
    from minecraft_mod_ai.host_typed_member_author import HostTypedMemberCompiler

    def author(self, router, messages, *, data_name, frame, require_effect, **kwargs):
        return author_scoped_source_body(
            router, messages, data_name=data_name, frame=frame, require_effect=require_effect,
        )

    monkeypatch.setattr(HostTypedMemberCompiler, "author", author)


def _run_java(tmp_path, source):
    java = shutil.which("java")
    if java is None:
        pytest.skip("Java runtime is required for the generated-code harness")
    sources = {
        "example/Feature.java": source,
        "net/fabricmc/api/ModInitializer.java": (
            "package net.fabricmc.api; public interface ModInitializer {void onInitialize();}"),
        "example/GameEvents.java": (
            "package example; public class GameEvents {"
            "private static java.util.function.Consumer<String> listener;"
            "public static void register(java.util.function.Consumer<String> value) {listener=value;}"
            "public static void fire(String value) {listener.accept(value);}}"),
        "example/Harness.java": (
            "package example; public class Harness {public static void main(String[] args) throws Exception {"
            "try(java.io.PrintStream gameplay = new java.io.PrintStream(args[0], "
            "java.nio.charset.StandardCharsets.UTF_8)) {System.setOut(gameplay);"
            "Feature feature=new Feature(); feature.onInitialize();"
            "GameEvents.fire(\"alpha\"); GameEvents.fire(\"alpha\"); GameEvents.fire(\"\");"
            "if(feature.claimCount()!=1) throw new AssertionError(\"first claim\");"
            "GameEvents.fire(\"beta\");"
            "if(feature.claimCount()!=2) throw new AssertionError(\"second claim\");"
            "System.out.print(\"claims=2\");}}}"),
    }
    files = []
    for name, content in sources.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        files.append(str(path))
    classes = tmp_path / "classes"
    compiled = subprocess.run(
        [java, "-m", "jdk.compiler/com.sun.tools.javac.Main", "-d", str(classes), *files],
        capture_output=True, text=True, timeout=30, check=False)
    assert compiled.returncode == 0, compiled.stdout + compiled.stderr
    # Capture ONLY application stdout after main starts. Some Colab JVMs
    # print cgroup/startup diagnostics on process stdout before main(), which
    # is not the application's output. Never strip/filter gameplay output.
    gameplay_stdout = tmp_path / "gameplay-stdout.txt"
    run = subprocess.run([java, "-cp", str(classes), "example.Harness",
                          str(gameplay_stdout)],
                         capture_output=True, text=True, timeout=30, check=False)
    assert run.returncode == 0, run.stdout + run.stderr
    assert gameplay_stdout.read_text(encoding="utf-8") == "claims=2"


@pytest.mark.parametrize("trigger", [
    "Player reaches a location and initiates a claim",
    "A location becomes eligible for automatic claiming",
])
def test_direct_source_authors_new_state_and_event_code_before_any_existing_site(trigger, tmp_path, scoped_source_transport):
    behavior, spec, context = _fixture()
    behavior["trigger"] = trigger
    coder = SourceCoder()
    source = compose_first_pass_java(
        coder, spec, [], construction_context=context, behaviors=[behavior])
    _run_java(tmp_path, source)
    assert len(coder.body_tasks) == 4
    registrar_task = coder.body_tasks[-1]
    assert registrar_task["assigned_behavior"]["trigger"] == trigger
    assert any("claim(String location)" in row["signature"]
               for row in registrar_task["declared_member_api"])


def test_direct_registrar_name_uses_the_canonical_behavior_identifier(scoped_source_transport):
    behavior, spec, context = _fixture()
    behavior["behavior_id"] = " new_gameplay "
    expected = "registerBehavior" + hashlib.sha256(b"new_gameplay").hexdigest()[:20]
    source = compose_first_pass_java(SourceCoder(), spec, [], construction_context=context, behaviors=[behavior])
    assert "private void " + expected + "()" in source
    assert "this." + expected + "();" in source


def test_production_entrypoint_does_not_run_capability_or_proof_planning(tmp_path, monkeypatch):
    from test_incremental_java_author import OperationCoder
    from test_incremental_java_pipeline import production_fixture
    build = production_fixture(tmp_path, monkeypatch)
    coder = OperationCoder()
    source = build(coder)
    count = len(coder.requests) + len(coder.expression_requests)
    assert build(coder) == source
    assert len(coder.requests) + len(coder.expression_requests) == count


def _repair_event_api():
    from minecraft_mod_ai.host_prerequisite_api import java_api_declarations

    return java_api_declarations(
        "package example; public class GameEvents { public static void outdated() {} "
        "public static void register() {} }", path="src/main/java/example/GameEvents.java")


class TypedRegistrationCoder:
    """Choose only callable IDs from the verified binding schema."""

    def __init__(self, choices, expected_context):
        self.choices = iter(choices)
        self.expected_context = expected_context
        self.context_seen = False
        self.rejected = []

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        assert role == "coder"
        prompt = json.loads(messages[-1]["content"])
        if data_name == "construction_operation_next":
            repair = prompt["authoring_contract"]["compiler_repair"]
            for key, value in self.expected_context.items():
                assert repair[key] == value
            self.context_seen = True
            if observation := (prompt.get("operation_observation") or {}):
                self.rejected.append(observation.get("diagnostic", ""))
            self.method = next(self.choices)
            if self.method == "complete":
                return {"action": "complete", "purpose": "The checked callback is complete"}
            if self.method == "revise":
                assert any("CONSTRUCTION_TYPED_MEMBER_COMPILER_NO_PROGRESS" in row for row in self.rejected)
                return {"action": "revise_node", "node_ref": "operation_0",
                        "purpose": "Use the materialized GameEvents.register method"}
            return {"action": "call", "node_id": prompt["slot_context"]["node_id"],
                    "purpose": f"Use the materialized GameEvents.{self.method} method"}
        assert data_name == "construction_operation_bind"
        symbol = next(branch["properties"]["symbol_ref"]["const"]
                      for branch in parameters["oneOf"]
                      if "#" + self.method + "(" in branch["properties"].get("symbol_ref", {}).get("const", ""))
        return {"action": "api", "symbol_ref": symbol, "input_purposes": [],
                "intended_contribution": "Register the verified event callback"}


def test_direct_registration_compiler_error_is_sent_back_to_the_source_writer():
    from minecraft_mod_ai.direct_feature_repair import repair_direct_feature_member

    behavior, _, _ = _fixture()
    name = "registerBehavior" + hashlib.sha256(behavior["behavior_id"].encode()).hexdigest()[:20]
    member = "private void " + name + "() {\nmissing();\n}"
    source = "package example;\npublic class Feature {\n" + member + "\n}\n"
    diagnostic = "Feature.java:4: error: cannot find symbol\nmissing();"
    coder = TypedRegistrationCoder(["register", "complete"], {
        "assigned_behaviors": [behavior], "javac_diagnostic": diagnostic, "current_member": member})
    repaired = repair_direct_feature_member(
        coder, source, diagnostic,
        context={"filename": "Feature.java", "target_path": "src/main/java/example/Feature.java",
                 "symbols": {}, "owner": "example.Feature", "api_evidence": {},
                 "prerequisite_api": [_repair_event_api()],
                 "attempt": 1, "behaviors": [behavior]})
    assert coder.context_seen
    assert "missing();" not in repaired
    assert "example.GameEvents.register();" in repaired


def test_direct_field_initializer_can_be_repaired_without_rewriting_the_class(monkeypatch, tmp_path):
    from test_host_typed_member_author import cls, node

    from minecraft_mod_ai import construction_author
    from minecraft_mod_ai.direct_feature_repair import repair_direct_feature_member

    source = ("package example;\npublic class Feature {\n"
              "private final java.util.Set<String> claimed = missing();\n"
              "public int claimCount() {return claimed.size();}\n}\n")
    java_set, hash_set = "java.util.Set", "java.util.HashSet"
    ctor = hash_set + "#<init>()"
    symbols = {name: cls(name) for name in ("java.lang.Object", "java.lang.String", java_set)}
    symbols[hash_set] = cls(hash_set)
    symbols[hash_set]["interfaces"] = [java_set]
    from minecraft_mod_ai.java_generic_signature import generic_contract

    symbols[hash_set].update(generic_contract(
        "<E:Ljava/lang/Object;>Ljava/util/AbstractSet<TE;>;Ljava/util/Set<TE;>;", "CLASS"))
    symbols[ctor] = {"kind": "CONSTRUCTOR", "owner": hash_set, "name": "<init>",
                     "parameters": [], "return_type": "void", "access": 1}
    symbols[java_set + "#size()"] = {
        "kind": "METHOD", "owner": java_set, "name": "size",
        "parameters": [], "return_type": "int", "access": 1025}

    def choose_initializer(_router, task, context):
        assert "cannot find symbol" in task.intent
        assert "missing();" in task.intent
        declared = context["symbols"][task.owner_symbol]
        assert declared["kind"] == "FIELD"
        assert declared["name"] == "claimed"
        verified_ctor = next(key for key, row in context["symbols"].items()
                             if row["kind"] == "CONSTRUCTOR" and row["owner"] == hash_set)
        graph = [node("initializer", "new", hash_set, symbol_ref=verified_ctor)]
        context["completion_validator"](graph)
        return graph

    monkeypatch.setattr(construction_author, "author_task_operations", choose_initializer)
    repaired = repair_direct_feature_member(
        object(), source, "Feature.java:3: error: cannot find symbol\nmissing();",
        context={"filename": "Feature.java", "target_path": "src/main/java/example/Feature.java",
                 "symbols": symbols, "owner": "example.Feature",
                 "api_evidence": {"target_api": [symbols[hash_set], symbols[ctor]]}, "attempt": 1})
    original, revised = source.splitlines(), repaired.splitlines()
    assert original[:2] == revised[:2] and original[3:] == revised[3:]
    assert revised[2] == "private final java.util.Set<String> claimed = new java.util.HashSet<>();"
    java = shutil.which("java")
    assert java, "JDK required to compile the actual repaired field"
    path = tmp_path / "Feature.java"
    path.write_text(repaired, encoding="utf-8")
    compiled = subprocess.run([java, "-m", "jdk.compiler/com.sun.tools.javac.Main",
                               "-Xlint:unchecked", "-Werror", "-d", str(tmp_path), str(path)],
                              capture_output=True, text=True, timeout=30, check=False)
    assert compiled.returncode == 0, compiled.stderr


def test_direct_repair_and_no_progress_retry_keep_behavior_and_existing_ui_contract():
    from minecraft_mod_ai.direct_feature_repair import repair_direct_feature_member

    behavior, _, _ = _fixture()
    name = "registerBehavior" + hashlib.sha256(behavior["behavior_id"].encode()).hexdigest()[:20]
    member = "private void " + name + "() {\nexample.GameEvents.outdated();\n}"
    source = "package example;\npublic class Feature {\n" + member + "\n}\n"
    requirements = {"original_feature_goal": "Claim eligible locations",
                    "implementation_requirements": "Keep the existing selected-location action",
                    "retained_typed_behavior": {"ui_owned_records": [{"action": "select_location"}]},
                    "owned_runtime_records": [{"name": "selected_location"}]}
    binding = {"selected_location": {"binding": "typed_input"}}
    diagnostic = "Feature.java:4: error: cannot find symbol\nexample.GameEvents.outdated();"
    coder = TypedRegistrationCoder(
        ["outdated", "complete", "revise", "register", "complete"],
        {**requirements, "assigned_behaviors": [behavior], "runtime_state_bindings": binding,
         "current_member": member, "javac_diagnostic": diagnostic})
    repaired = repair_direct_feature_member(
        coder, source, diagnostic,
        context={"filename": "Feature.java", "target_path": "src/main/java/example/Feature.java",
                 "symbols": {}, "owner": "example.Feature", "api_evidence": {},
                 "prerequisite_api": [_repair_event_api()],
                 "attempt": 1, "behaviors": [behavior], "runtime_state_bindings": binding,
                 "implementation_context": requirements})
    assert any("CONSTRUCTION_TYPED_MEMBER_COMPILER_NO_PROGRESS" in row for row in coder.rejected)
    assert "outdated();" not in repaired
    assert repaired.count("example.GameEvents.register();") == 1


def test_direct_compile_includes_existing_qualified_ui_source_without_proof_receipts(tmp_path):
    from minecraft_mod_ai.java_source_snapshot import materialized_java_sources

    files = {
        "src/main/java/example/actions/Occurrence.java": (
            "package example.actions; public class Occurrence {"
            "public static void claim() {example.inputs.Selection.read();}}"),
        "src/main/java/example/inputs/Selection.java": (
            "package example.inputs; public class Selection {public static void read() {}}"),
        "src/main/java/example/unused/Decoy.java": (
            "package example.unused; public class Decoy {}"),
        "src/client/java/example/client/ClientOnly.java": (
            "package example.client; public class ClientOnly {}"),
    }
    for name, code in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(code)
    source = ("package example; public class Feature {"
              "void start() {example.actions.Occurrence.claim();}"
              "/* example.unused.Decoy.fake(); */"
              "String note=\"example.unused.Decoy.fake();\";}")
    companions = materialized_java_sources(
        source, project_root=tmp_path, target_path="src/main/java/example/Feature.java",
        include_qualified_sources=True)
    assert set(companions) == {
        "src/main/java/example/actions/Occurrence.java",
        "src/main/java/example/inputs/Selection.java",
    }


def test_production_direct_compiler_stages_qualified_dependency_without_receipts(tmp_path, monkeypatch):
    from minecraft_mod_ai.construction_project_compile import (
        verify_java_source_with_dependencies,
    )
    from minecraft_mod_ai.java_lsp import _resolve_project_java_home
    # Exercise the actual target JDK, not a Unix shell named javac on Windows.
    jdk = _resolve_project_java_home(17, require_compiler=True)
    assert jdk.is_dir()
    dependency = tmp_path / "src/main/java/example/actions/Occurrence.java"
    dependency.parent.mkdir(parents=True)
    dependency.write_text("package example.actions; public class Occurrence {public static void claim() {}}")
    source = "package example; public class Feature {void start() {example.actions.Occurrence.claim();}}"
    context = {"project_root": str(tmp_path), "target": {"java_version": 17},
               "java_classpath": [str(tmp_path / "empty-classpath")]}
    kwargs = {"target_path": "src/main/java/example/Feature.java", "filename": "Feature.java"}
    with pytest.raises(ValueError, match="does not exist"):
        verify_java_source_with_dependencies(source, context=context, **kwargs)
    context["host_direct_feature_source"] = True
    companions = verify_java_source_with_dependencies(source, context=context, **kwargs)
    assert set(companions) == {"src/main/java/example/actions/Occurrence.java"}
