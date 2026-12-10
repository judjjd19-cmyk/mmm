"""Isolated regression tests for source- and diagnostic-driven construction.

Works without Fabric/Minecraft/JDK downloads by mocking the code dependencies.
Production still needs a REAL Minecraft 26.2 Gradle/GameTest run.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest

from minecraft_mod_ai import construction_coverage as _real_coverage
from minecraft_mod_ai import java_region_parser as _real_java_parser


def load_author(monkeypatch, tmp_path):
    root_name = 'minecraft_mod_ai'
    def dependency(name, **attributes):
        obj = types.ModuleType(root_name + '.' + name)
        obj.__dict__.update(attributes)
        monkeypatch.setitem(sys.modules, root_name + '.' + name, obj)
        return obj

    def digest(v):
        return hashlib.sha256(json.dumps(v, ensure_ascii=False, sort_keys=True,
            separators=(',', ':'),default=str).encode()).hexdigest()

    from contextlib import nullcontext
    def checkpoint_read(path, identity):
        if not path.exists():
            return {}
        value = json.loads(path.read_text())
        assert value['identity'] == identity
        return value['members']
    def checkpoint_save(path, identity, members):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'identity':identity,'members':members}))

    dependency('construction_direct_writer',
               _digest=digest, _claim_checkpoint=lambda path:nullcontext(),
               _read_checkpoint=checkpoint_read, _save_checkpoint=checkpoint_save,
               _evidence=lambda index, intent, source_pages:{'target_api':[], 'source':[]})
    dependency('construction_retrieval', ConstructionEvidenceIndex=lambda *a,**k:types.SimpleNamespace(by_owner={}))
    observations = []
    def observe_parse(source):
        observations.append(('parsed', source))
        return _real_java_parser._parse(source)

    # Keep the actual parser ABI and only observe entry into its parse call.
    parser = types.ModuleType(root_name + '.java_region_parser')
    parser.__dict__.update(vars(_real_java_parser))
    parser._parse = observe_parse
    monkeypatch.setitem(sys.modules, root_name + '.java_region_parser', parser)
    def compile_unit(src, *, classpath, java_version, filename):
        observations.append(('compiled',src))
        if 'INVALID_API' in src:
            raise ValueError('JAVA_ANALYSIS_FAILED: cannot find symbol INVALID_API')
        return []
    dependency('construction_project_compile', verify_java_source_with_dependencies=lambda source,**kw:
               compile_unit(source,classpath=kw['context']['java_classpath'],
                            java_version=kw['context']['target']['java_version'], filename=kw['filename']))
    coverage = dependency('construction_coverage', **vars(_real_coverage))
    coverage.record_authored_source_calls = lambda *a, **k: observations.append(('coverage',a))

    module_path = Path(__file__).resolve().parents[1] / 'minecraft_mod_ai' / 'construction_file_author.py'
    spec = importlib.util.spec_from_file_location(root_name+'.construction_file_author',module_path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    context = {'project_root':str(tmp_path), 'target':{'loader':'fabric','java_version':25,
        'minecraft_version':'26.2'}, 'symbols':{}, 'source_pages':{},'java_classpath':['classpath.jar'],
        'prerequisite_hashes':{}, 'feature_work_order_sha256':'abc'}
    source_spec = {'requirement':'Register test item','target_path':'src/main/java/demo/ModUnit.java',
                   'side':'COMMON', 'bindings':{}}
    return module, context, source_spec, observations


GOOD = 'package demo;\npublic class ModUnit {\n public static void register(){System.out.println("ok");}\n}\n'
BAD = GOOD.replace('System.out.println("ok")','INVALID_API()')


class Router:
    def __init__(self, replies):
        self.replies = iter(replies)
        self.calls = []
    def generate_text(self, role, messages, **kwargs):
        self.calls.append((role,list(messages),kwargs))
        return next(self.replies)


def create(module, context, source_spec, router):
    return module.compose_complete_source(router,source_spec,context,
        package='demo',name='ModUnit',owner='demo.ModUnit')


def test_wrong_package_never_accepted(monkeypatch,tmp_path):
    module, context, spec, _ = load_author(monkeypatch, tmp_path)
    with pytest.raises(module.ConstructionFileError, match='PACKAGE_MISMATCH'):
        module._check_identity(GOOD.replace('package demo','package wrong'),'demo','ModUnit')


def test_registration_comment_and_string_cannot_satisfy_contract(monkeypatch, tmp_path):
    module, context, spec, _ = load_author(monkeypatch, tmp_path)
    bid = 'behavior-a'
    registrar = 'registerBehavior' + hashlib.sha256(bid.encode()).hexdigest()[:20]
    spec['bindings'] = {'request_feature_entrypoint': True,
        'construction_behaviors_json': json.dumps([{'behavior_id':bid, 'intent':'give item'}])}
    comment = (f'package demo;\npublic class ModUnit implements net.fabricmc.api.ModInitializer {{\n'
        f'// void {registrar}() {{ System.out.println("pretend"); }}\n'
        f'public void onInitialize() {{ System.out.println("this.{registrar}();"); }}\n}}\n')
    with pytest.raises(module.ConstructionFileError, match='BEHAVIOR_METHOD_MISSING'):
        module._check_entrypoint(comment, spec)
    wrong_call = (f'package demo; public class ModUnit implements net.fabricmc.api.ModInitializer {{\n'
        f'private void {registrar}() {{ System.out.println("test"); }}\n'
        f'public void onInitialize() {{ /* this.{registrar}(); */ }}\n}}')
    with pytest.raises(module.ConstructionFileError, match='BEHAVIOR_REGISTRATION_MISSING'):
        module._check_entrypoint(wrong_call, spec)


def test_identity_not_satisfied_by_comments(monkeypatch, tmp_path):
    module, _, _, _ = load_author(monkeypatch, tmp_path)
    bad = ('// package demo;\n'
           'package bad; public class ModUnit { String s = "public class ModUnit"; }')
    with pytest.raises(module.ConstructionFileError, match='PACKAGE_MISMATCH'):
        module._check_identity(bad, 'demo', 'ModUnit')


def test_model_to_real_javac_to_diagnostic_repair_to_checkpoint(monkeypatch, tmp_path):
    """Exercise the live typed production pipeline through a real compiler and replay."""
    from incremental_value_model import structured_values
    from test_incremental_java_author import OperationCoder, _compile_claims
    from test_incremental_java_pipeline import production_fixture

    build = production_fixture(tmp_path, monkeypatch)

    @structured_values
    class FixableCoder(OperationCoder):
        def __init__(self):
            super().__init__()
            self.repairs = []

        def generate_structured_data(self, role, messages, *, data_name, parameters):
            if data_name.endswith("repair_target"):
                return {"repair": "mapped_operand"}
            return super().generate_structured_data(role, messages, data_name=data_name, parameters=parameters)

        def value_answer(self, role, messages, *, data_name, source_frame):
            task = json.loads(messages[-1]["content"])
            if "javac_diagnostic" in task:
                self.repairs.append(task)
                return super().value_answer(role, messages, data_name=data_name, source_frame=source_frame)
            if task["expression_slot"] == "value":
                return source_frame["prefix"] + '"missingAmount"' + source_frame["suffix"]
            return super().value_answer(role, messages, data_name=data_name, source_frame=source_frame)

    coder = FixableCoder()
    source = build(coder)
    assert "missingAmount" not in source
    assert len(coder.repairs) == 1
    assert "bad operand types" in coder.repairs[0]["javac_diagnostic"] or (
        "incompatible types" in coder.repairs[0]["javac_diagnostic"])
    assert "missingAmount" in coder.repairs[0]["javac_diagnostic"]
    assert coder.repairs[0]["repair_slot"] == "value"
    assert coder.repairs[0]["rejected_operation"]["operator"] == "+="
    _compile_claims(tmp_path, source)
    assert list((tmp_path / ".mmm" / "construction_host_files").glob("*.json"))
    model_calls = len(coder.requests) + len(coder.expression_requests) + len(coder.repairs)
    assert build(coder) == source
    assert len(coder.requests) + len(coder.expression_requests) + len(coder.repairs) == model_calls


def test_diagnostic_evidence_uses_existing_symbols_not_guessed_api(monkeypatch,tmp_path):
    author, context, spec, _ = load_author(monkeypatch, tmp_path)
    context['symbols'] = {
        'net.minecraft.core.registries.BuiltInRegistries': {
            'kind':'CLASS','owner':'net.minecraft.core.registries.BuiltInRegistries',
            'name':'BuiltInRegistries'},
        'net.minecraft.core.registries.BuiltInRegistries#ENTITY_TYPE': {
            'kind':'FIELD','owner':'net.minecraft.core.registries.BuiltInRegistries',
            'name':'ENTITY_TYPE','return_type':'Registry<EntityType<?>>','static':True},
        'net.minecraft.core.registries.BuiltInRegistries#BIOME': {
            'kind':'FIELD','owner':'net.minecraft.core.registries.BuiltInRegistries',
            'name':'BIOME','return_type':'Registry<Biome>','static':True},
    }
    bad = 'package demo; class Thing { void f() { BuiltInRegistries.HOSTILE_ENTITY_TYPE.toString(); }}'
    error = 'JAVA_PROJECT_ANALYSIS_FAILED:\n symbol:   variable BuiltInRegistries\n location: class Thing'
    evidence = author._diagnostic_api_evidence(context,bad,error)
    assert evidence[0]['verified_class'].endswith('BuiltInRegistries')
    names = [entry['name'] for entry in evidence[0]['members']]
    assert 'ENTITY_TYPE' in names
    assert 'HOSTILE_ENTITY_TYPE' not in names
    assert evidence[0]['behavior_verified'] is False


def test_entrypoint_rejects_noop_registrars(monkeypatch, tmp_path):
    module, _, spec, _ = load_author(monkeypatch, tmp_path)
    behavior_id = 'alien-spawn'
    registrar = 'registerBehavior' + hashlib.sha256(behavior_id.encode()).hexdigest()[:20]
    spec['bindings'] = {
        'request_feature_entrypoint': True,
        'construction_behaviors_json': json.dumps([{'behavior_id': behavior_id, 'intent': 'spawn alien'}]),
    }
    for body in ('return;', ';', 'return; /* pretend to spawn */'):
        source = (
            'package demo;\n'
            'public class ModUnit implements net.fabricmc.api.ModInitializer {\n'
            f'  private void {registrar}() {{ {body} }}\n'
            f'  public void onInitialize() {{ this.{registrar}(); }}\n'
            '}\n'
        )
        with pytest.raises(module.ConstructionFileError, match='BEHAVIOR_NOOP'):
            module._check_entrypoint(source, spec)


def _large_api_context():
    return {'target_api': [], 'source': [], 'typed_input_producers': [],
            'class_members': [
                {'verified_class': f'example.Api{i}',
                 'declaration': {'kind': 'CLASS', 'owner': f'example.Api{i}', 'name': f'Api{i}'},
                 'members': [{'kind': 'METHOD', 'owner': f'example.Api{i}',
                              'name': f'auxiliary{n}', 'parameters': [], 'return_type': 'void'}
                             for n in range(16)],
                 'evidence': 'actual_target_symbol_index', 'behavior_verified': False}
                for i in range(12)]}


def _raise_context_pressure():
    from minecraft_mod_ai.llama_finish_reason_contract import LlamaCompletionBoundaryError, CONTEXT_PRESSURE
    try:
        raise LlamaCompletionBoundaryError('49422 input tokens exceed 32768 context',
            kind=CONTEXT_PRESSURE, prompt_tokens=49422)
    except LlamaCompletionBoundaryError as exc:
        raise RuntimeError('backend rejected exact context') from exc


def _declaration_schema(fields=("name", "visibility")):
    return {"type": "object", "properties": {
        "name": {"type": "string", "maxLength": 32},
        **({"visibility": {"type": "string", "enum": ["public", "private"]}}
           if "visibility" in fields else {}),
    }, "required": list(fields), "additionalProperties": False}


def _declaration_task():
    task = {"requirement": "Register the provider", "target": {"java_version": 21},
            "feature_work_order": {"acceptance": {"max_compiler_repair_attempts": 0}}}
    return [{"role": "user", "content": json.dumps(task)}]


def _raise_declaration_boundary(kind, *, exhausted=False):
    from minecraft_mod_ai.llama_finish_reason_contract import (
        LlamaCompletionBoundaryError,
        mark_context_recovery_exhausted,
    )
    cause = LlamaCompletionBoundaryError(
        "structured declaration transport hit its limit", kind=kind,
        partial_message={"content": '{"name":"unfinished'})
    if exhausted:
        mark_context_recovery_exhausted(cause)
    raise RuntimeError("model backend rejected declaration") from cause


class DeclarationBoundaryRouter:
    def __init__(self, stop, *, fail_pages=False):
        self.stop = stop
        self.fail_pages = fail_pages
        self.calls = []

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        assert role == "coder"
        fields = tuple(parameters["properties"])
        self.calls.append((data_name, messages, fields))
        if len(self.calls) == 1 or self.fail_pages:
            self.stop()
        assert len(fields) == 1, "a retry must narrow the actual schema"
        assert all("unfinished" not in row["content"] for row in messages)
        return {field: {"name": "provider", "visibility": "public"}[field] for field in fields}


def test_context_pressure_recovers_without_spending_compiler_repair(monkeypatch, tmp_path):
    from minecraft_mod_ai.first_pass_java_source import _one_structured_action
    from minecraft_mod_ai.llama_finish_reason_contract import CONTEXT_PRESSURE

    # Exercise the grouped progressive branch, where sending the full scalar
    # group again would repeat the exact schema that ran out of context.
    monkeypatch.setattr("minecraft_mod_ai.progressive_builds.progressive_builds_enabled", lambda: True)
    task = _declaration_task()
    router = DeclarationBoundaryRouter(lambda: _raise_declaration_boundary(CONTEXT_PRESSURE))
    assert _one_structured_action(router, task, name="declare", schema=_declaration_schema()) == {
        "name": "provider", "visibility": "public"}
    assert [fields for _, _, fields in router.calls] == [("name", "visibility"), ("name",), ("visibility",)]
    assert all(json.loads(task[0]["content"]) in [
        json.loads(row["content"]) for row in messages
        if row["role"] == "user" and row["content"].startswith("{")]
        for _, messages, _ in router.calls)
    assert not list(tmp_path.rglob("*.java"))


def _raise_output_exhaustion():
    from minecraft_mod_ai.llama_finish_reason_contract import OUTPUT_EXHAUSTED

    _raise_declaration_boundary(OUTPUT_EXHAUSTED)


def test_output_exhaustion_compacts_optional_api_once_without_accepting_partial(monkeypatch):
    from minecraft_mod_ai.first_pass_java_source import _one_structured_action

    monkeypatch.setattr("minecraft_mod_ai.progressive_builds.progressive_builds_enabled", lambda: False)
    router = DeclarationBoundaryRouter(_raise_output_exhaustion)
    assert _one_structured_action(router, _declaration_task(),
                                  name="declare", schema=_declaration_schema()) == {
        "name": "provider", "visibility": "public"}
    assert [fields for _, _, fields in router.calls] == [("name", "visibility"), ("name",), ("visibility",)]
    assert [name for name, _, _ in router.calls] == ["declare", "declare_name", "declare_visibility"]


def test_output_exhaustion_is_not_retried_without_reducible_api():
    from minecraft_mod_ai.first_pass_java_source import _one_structured_action

    router = DeclarationBoundaryRouter(_raise_output_exhaustion, fail_pages=True)
    with pytest.raises(RuntimeError, match="model backend rejected declaration"):
        _one_structured_action(router, _declaration_task(),
                               name="declare", schema=_declaration_schema(("name",)))
    assert len(router.calls) == 1


def test_output_exhaustion_has_only_one_recovery_even_if_api_can_shrink_again(monkeypatch):
    from minecraft_mod_ai.first_pass_java_source import _one_structured_action

    monkeypatch.setattr("minecraft_mod_ai.progressive_builds.progressive_builds_enabled", lambda: True)
    router = DeclarationBoundaryRouter(_raise_output_exhaustion, fail_pages=True)
    with pytest.raises(RuntimeError, match="model backend rejected declaration"):
        _one_structured_action(router, _declaration_task(), name="declare", schema=_declaration_schema())
    assert [fields for _, _, fields in router.calls] == [("name", "visibility"), ("name",)]


def _compile_diagnostic(tmp_path, source):
    import shutil
    import subprocess

    java = shutil.which("java")
    assert java, "JDK required for the compile/repair regression"
    target = tmp_path / "ModUnit.java"
    dependency = tmp_path / "CheckedApi.java"
    target.write_text(source, encoding="utf-8")
    dependency.write_text(
        "package demo; public final class CheckedApi { "
        "public static int initial() { return 1; } "
        "public static int correctedOne() { return 2; } "
        "public static int correctedTwo() { return 3; } }", encoding="utf-8")
    result = subprocess.run([java, "-m", "jdk.compiler/com.sun.tools.javac.Main",
        "-proc:none", "-Xdiags:verbose", "-d", str(tmp_path), str(target), str(dependency)],
        capture_output=True, text=True, timeout=30, check=False)
    return result.returncode, result.stderr


def _repair_source(call):
    return ("package demo;\npublic class ModUnit {\n"
            "public static int untouched() { return 11; }\n"
            f"public int value() {{\nreturn demo.CheckedApi.{call}();\n}}\n"
            "}\n")


def _indexed_repair(root_names=("initial", "correctedOne", "correctedTwo")):
    owner = "demo.CheckedApi"
    declaration = {"kind": "CLASS", "owner": owner, "name": "CheckedApi",
                   "access": 17}
    methods = {name: {"kind": "METHOD", "owner": owner, "access": 9,
                      "name": name, "parameters": [], "return_type": "int", "static": True}
               for name in root_names}
    index = {owner: declaration, **{owner + "#" + key + "()": row for key, row in methods.items()}}
    evidence = {"class_members": [{"verified_class": owner, "declaration": declaration,
                                  "members": [methods["initial"]]}]}
    return index, evidence


def _repair_member(router, source, diagnostic, *, attempt=1, root_names=None):
    from minecraft_mod_ai.construction_host_member_repair import repair_compiler_member

    symbols, evidence = _indexed_repair() if root_names is None else _indexed_repair(root_names)
    return repair_compiler_member(
        router, source, diagnostic, filename="ModUnit.java",
        target_path="src/main/java/demo/ModUnit.java", owner="demo.ModUnit",
        symbols=symbols, api_evidence=evidence, attempt=attempt,
        original_requirement="Read a verified provider and retain independent methods")


def _focused_repair_task(messages):
    return next(payload for message in messages if message["role"] == "user"
                and message["content"].startswith("{")
                if "current_member" in (payload := json.loads(message["content"])))


def _diagnostic_record(task):
    records = [row for row in task["compiler_member_api"]
               if row["verified_class"] == "demo.CheckedApi"]
    assert len(records) == 1
    return records[0]


def test_compiler_repairs_do_not_accumulate_old_source_and_api_history(tmp_path):
    first = _repair_source("missingFirst")
    status, error = _compile_diagnostic(tmp_path, first)
    assert status and "missingFirst" in error
    router = ScopedMemberStreamRouter(
        ["return demo.CheckedApi.missingSecond();", "return demo.CheckedApi.correctedTwo();"])
    second = _repair_member(router, first, error)
    status, second_error = _compile_diagnostic(tmp_path, second)
    assert status and "missingSecond" in second_error
    final = _repair_member(router, second, second_error, attempt=2)
    assert _compile_diagnostic(tmp_path, final)[0] == 0
    assert "public static int untouched() { return 11; }" in final
    assert len(router.calls) == 2
    task = _focused_repair_task(router.calls[-1][1])
    assert "missingSecond()" in task["current_member"]
    assert "cannot find symbol" in task["javac_diagnostic"]
    assert "missingFirst" not in json.dumps(router.calls[-1][1])
    assert task["current_member"] == task["previous_implementation"]


def test_pressure_during_repair_preserves_complete_failed_source(tmp_path):
    from minecraft_mod_ai.llama_finish_reason_contract import CONTEXT_PRESSURE
    from minecraft_mod_ai.model_adapters.base import ModelBackendError

    def overflow():
        from minecraft_mod_ai.llama_finish_reason_contract import LlamaCompletionBoundaryError
        cause = LlamaCompletionBoundaryError("context unavailable", kind=CONTEXT_PRESSURE)
        raise ModelBackendError(role="coder", model_id="test", cause=cause) from cause

    failing = _repair_source("missingFirst")
    status, diagnostic = _compile_diagnostic(tmp_path, failing)
    assert status and "cannot find symbol" in diagnostic
    rejected = ScopedMemberStreamRouter([overflow])
    with pytest.raises(ModelBackendError, match="context unavailable"):
        _repair_member(rejected, failing, diagnostic)
    assert len(rejected.calls) == 1
    assert (tmp_path / "ModUnit.java").read_text(encoding="utf-8") == failing
    recovered = ScopedMemberStreamRouter(["return demo.CheckedApi.correctedOne();"])
    fixed = _repair_member(recovered, failing, diagnostic)
    recovered_task = _focused_repair_task(recovered.calls[0][1])
    assert recovered_task == _focused_repair_task(rejected.calls[0][1])
    assert "return demo.CheckedApi.missingFirst();" in recovered_task["current_member"]
    assert "cannot find symbol" in recovered_task["javac_diagnostic"]
    assert _compile_diagnostic(tmp_path, fixed)[0] == 0


def test_diagnostic_dedup_preserves_other_initial_contracts_for_same_class(tmp_path):
    failing = _repair_source("missingFirst")
    status, diagnostic = _compile_diagnostic(tmp_path, failing)
    assert status
    router = ScopedMemberStreamRouter(["return demo.CheckedApi.correctedOne();"])
    fixed = _repair_member(router, failing, diagnostic)
    task = _focused_repair_task(router.calls[0][1])
    record = _diagnostic_record(task)
    names = [row["name"] for row in record["members"]]
    assert len(names) == len(set(names))
    assert {"initial", "correctedOne"} <= set(names)
    assert "missingFirst" in record["unavailable_requested_members"]
    assert "missingFirst" not in names
    assert _compile_diagnostic(tmp_path, fixed)[0] == 0


def test_second_repair_retains_discovery_and_prior_verified_contracts(tmp_path):
    first = _repair_source("missingFirst")
    status, diagnostic = _compile_diagnostic(tmp_path, first)
    assert status
    router = ScopedMemberStreamRouter(
        ["return demo.CheckedApi.correctedOne() + demo.CheckedApi.missingSecond();",
         "return demo.CheckedApi.correctedOne() + demo.CheckedApi.correctedTwo();"])
    second = _repair_member(router, first, diagnostic, root_names=("initial", "correctedOne"))
    status, diagnostic = _compile_diagnostic(tmp_path, second)
    assert status and "missingSecond" in diagnostic
    final = _repair_member(router, second, diagnostic, attempt=2)
    first_view = _diagnostic_record(_focused_repair_task(router.calls[0][1]))
    second_view = _diagnostic_record(_focused_repair_task(router.calls[1][1]))
    assert {"initial", "correctedOne"} <= {row["name"] for row in first_view["members"]}
    assert {"initial", "correctedOne", "correctedTwo"} <= {row["name"] for row in second_view["members"]}
    assert "missingSecond" in second_view["unavailable_requested_members"]
    assert _compile_diagnostic(tmp_path, final)[0] == 0


def test_context_recovery_never_retries_an_unchanged_mandatory_prompt():
    from minecraft_mod_ai.first_pass_java_source import _one_structured_action
    from minecraft_mod_ai.llama_finish_reason_contract import CONTEXT_PRESSURE

    router = DeclarationBoundaryRouter(lambda: _raise_declaration_boundary(CONTEXT_PRESSURE),
                                       fail_pages=True)
    with pytest.raises(RuntimeError, match="model backend rejected declaration"):
        _one_structured_action(router, _declaration_task(),
                               name="declare", schema=_declaration_schema(("name",)))
    assert len(router.calls) == 1


def test_exhausted_canonical_context_recovery_is_not_started_again():
    from minecraft_mod_ai.first_pass_java_source import _one_structured_action
    from minecraft_mod_ai.llama_finish_reason_contract import (
        CONTEXT_PRESSURE,
        context_recovery_exhausted,
    )

    router = DeclarationBoundaryRouter(lambda: _raise_declaration_boundary(
        CONTEXT_PRESSURE, exhausted=True))
    with pytest.raises(RuntimeError, match="model backend rejected declaration") as error:
        _one_structured_action(router, _declaration_task(), name="declare", schema=_declaration_schema())
    assert context_recovery_exhausted(error.value)
    assert len(router.calls) == 1


def test_non_context_backend_error_is_not_retried():
    from minecraft_mod_ai.first_pass_java_source import _one_structured_action

    def unavailable():
        raise RuntimeError("server unavailable")

    router = DeclarationBoundaryRouter(unavailable)
    with pytest.raises(RuntimeError, match="server unavailable"):
        _one_structured_action(router, _declaration_task(), name="declare", schema=_declaration_schema())
    assert len(router.calls) == 1


def test_context_compaction_preserves_generic_factories_and_referenced_overloads():
    from minecraft_mod_ai.construction_file_prompt import compact_api_observations
    api = _large_api_context()
    factory = {'kind': 'METHOD', 'owner': 'example.Api0', 'name': 'fromConfig',
               'static': True, 'return_type': 'example.Api0<java.lang.String>',
               'parameters': ['example.Config<java.lang.String>']}
    overloads = [{'kind': 'METHOD', 'owner': 'example.Api0', 'name': 'wanted',
                  'parameters': [type_], 'return_type': 'void'}
                 for type_ in ('int', 'java.lang.String')]
    api['class_members'][0]['members'].extend([*overloads, factory])
    source = 'package demo; class ModUnit { void f() { api.wanted(1); } }'
    prompt = {'requirement': '정확한 전체 요구사항', 'previous_source': source,
              'inspected_target_api': api}
    messages = [{'role': 'user', 'content': json.dumps(prompt, ensure_ascii=False)}]
    result = compact_api_observations(messages)
    assert result is not None
    current = json.loads(result[0]['content'])
    assert current['previous_source'] == source
    assert current['requirement'] == prompt['requirement']
    members = current['inspected_target_api']['class_members'][0]['members']
    assert factory in members
    assert all(row in members for row in overloads)


def test_module_binding_values_reach_the_complete_file_author(monkeypatch, tmp_path):
    module, context, spec, _ = load_author(monkeypatch, tmp_path)
    bindings = {'module_config_json': [{'key': 'max_health', 'value': 100.0},
                                     {'key': 'movement_speed', 'value': 0.25}]}
    context['binding_pages'] = bindings
    from minecraft_mod_ai import first_pass_java_source

    prompts = []
    def author_complete_unit(router, unit, messages, **kwargs):
        assert unit["language"] == "java"
        prompts.append(json.loads(messages[1]["content"]))
        return GOOD
    monkeypatch.setattr(first_pass_java_source, "compose_first_pass_java", author_complete_unit)
    spec["language"] = "java"
    router = Router([])
    assert create(module, context, spec, router) == GOOD
    assert router.calls == []
    assert len(prompts) == 1
    assert prompts[0]["construction_bindings"] == bindings


def test_feature_entrypoint_keeps_gameplay_api_intent(monkeypatch, tmp_path):
    """A file's registration leaf cannot suppress its requested teleport/trade actions."""
    module, context, spec, _ = load_author(monkeypatch, tmp_path)
    context['authoring_contract'] = {
        'canonical_leaf': 'minecraft/entity/registry',
        'responsibility': 'Register supplied entities',
        'host_requirements': {'symbols': ['EntityType']},
    }
    writer = sys.modules['minecraft_mod_ai.construction_direct_writer']
    monkeypatch.setattr(writer, '_evidence', lambda index, intent, pages: {
        'target_api': [], 'source': [], 'lookup_purpose': intent,
    })
    request = 'Teleport the player and trade with the alien'
    kwargs = {'target_path': spec['target_path'],
              'owner': 'demo.ModUnit', 'router': Router([])}
    registration = module._evidence(context, request, **kwargs)
    entrypoint = module._evidence(context, request, feature_entrypoint=True, **kwargs)
    assert registration['lookup_purpose'].startswith('register entity in registry')
    assert 'Teleport' not in registration['lookup_purpose']
    assert entrypoint['lookup_purpose'] == request


def _raise_repeated_stream_output():
    from minecraft_mod_ai.llama_completion_liveness_contract import LlamaDegenerateOutputError
    from minecraft_mod_ai.model_adapters.base import ModelBackendError

    cause = LlamaDegenerateOutputError(
        "LLAMA_DEGENERATE_REPEATED_OUTPUT: repeated 87-character pattern")
    raise ModelBackendError(role="coder", model_id="test", cause=cause) from cause


class ScopedMemberStreamRouter:
    supports_java_source_frame = True

    def __init__(self, replies):
        self.replies = iter(replies)
        self.calls = []

    def generate_structured_data(self, role, messages, *, data_name, parameters, java_source_frame):
        self.calls.append((data_name, messages, parameters, java_source_frame))
        assert role == "coder"
        assert parameters["required"] == ["implementation"]
        assert parameters["additionalProperties"] is False
        reply = next(self.replies)
        if callable(reply):
            reply()
        return {"implementation": reply}

    def generate_text(self, *args, **kwargs):
        pytest.fail("Raw file text must never be requested for this member")


def _author_streamed_member(tmp_path, router):
    from minecraft_mod_ai.construction_journal import JournaledConstructionRouter
    from minecraft_mod_ai.host_java_member_escalation import author_scoped_source_body

    spec = {"language": "java", "target_path": "src/main/java/demo/ModUnit.java"}
    context = {"target": {"minecraft": "26.2"}, "prerequisite_hashes": {}}
    frame = {"kind": "method", "prefix": "private int value() {\n", "suffix": "\n}"}
    messages = [{"role": "user", "content": json.dumps({
        "requirement": "Return the saved code", "response_source_frame": frame})}]
    journaled = JournaledConstructionRouter(router, tmp_path, spec, context)
    return author_scoped_source_body(
        journaled, messages, data_name="streamed_value", frame=frame, require_effect=False)


def test_repeated_stream_decoding_switches_to_bounded_recovery_with_immutable_frame(tmp_path):
    router = ScopedMemberStreamRouter([_raise_repeated_stream_output, "return 7;"])
    result = _author_streamed_member(tmp_path, router)
    assert result == "private int value() {\nreturn 7;\n}"
    first, recovery = router.calls
    assert first[3].get("decode_recovery") is not True
    assert recovery[3]["decode_recovery"] is True
    assert recovery[3]["prefix"] == first[3]["prefix"]
    diagnostic = json.loads(recovery[1][-1]["content"])
    assert "MEMBER_DECODE_REPEATED" in diagnostic["diagnostic"]
    assert diagnostic["previous_implementation"] is None
    replay = ScopedMemberStreamRouter([])
    assert _author_streamed_member(tmp_path, replay) == result
    assert replay.calls == []


def test_repeated_stream_followed_by_invalid_member_fails_atomically(tmp_path):
    invalid = "public int value() { return 13; }"
    router = ScopedMemberStreamRouter([_raise_repeated_stream_output, invalid, invalid])
    with pytest.raises(ValueError):
        _author_streamed_member(tmp_path, router)
    assert len(router.calls) == 3
    assert router.calls[1][3]["decode_recovery"] is True
    assert router.calls[2][3].get("decode_recovery") is not True
    # The rejected field/method cannot be replayed as a published answer.
    success = ScopedMemberStreamRouter(["return 7;"])
    assert _author_streamed_member(tmp_path, success) == "private int value() {\nreturn 7;\n}"
    assert len(success.calls) == 1


def test_repeated_stream_recovery_never_replays_unbounded(tmp_path):
    from minecraft_mod_ai.model_adapters.base import ModelBackendError

    router = ScopedMemberStreamRouter([_raise_repeated_stream_output] * 2)
    with pytest.raises(ModelBackendError, match="LLAMA_DEGENERATE_REPEATED_OUTPUT"):
        _author_streamed_member(tmp_path, router)
    assert len(router.calls) == 2
    assert router.calls[1][3]["decode_recovery"] is True
    later = ScopedMemberStreamRouter(["return 3;"])
    assert _author_streamed_member(tmp_path, later) == "private int value() {\nreturn 3;\n}"
    assert len(later.calls) == 1


def test_registry_leaf_queries_true_action_not_generic_implement(monkeypatch, tmp_path):
    module, context, spec, _ = load_author(monkeypatch, tmp_path)
    context['authoring_contract'] = {
        'canonical_leaf': 'minecraft/entity/registry',
        'responsibility': 'Implement only the registry responsibility of the supplied entity artifact.',
        'host_requirements': {'symbols': ['EntityType']},
    }
    intent = module._file_api_intent(context, 'Fight aliens and colonize planets.')
    assert intent.startswith('register entity in registry')
    assert 'EntityType' in intent
    assert 'Implement' not in intent and 'Fight aliens' not in intent
    assert module._file_api_intent(context, 'Fight aliens', feature_entrypoint=True) == 'Fight aliens'


def test_compiler_diagnostic_precedes_placeholder_when_both_are_broken(monkeypatch, tmp_path):
    """Do not mask a fake Minecraft method behind a generic TODO exception."""
    module, context, spec, observations = load_author(monkeypatch, tmp_path)
    source = BAD.replace('INVALID_API()', 'INVALID_API(); throw new UnsupportedOperationException()')
    # Exercise the production verification boundary, not the removed
    # whole-file repair transport. The first error must be the javac result.
    with pytest.raises(ValueError, match="cannot find symbol INVALID_API") as error:
        module._verify_full_source(source, spec, context, package="demo", name="ModUnit")
    assert "CONSTRUCTION_FILE_UNIMPLEMENTED_PLACEHOLDER" not in str(error.value)
    assert ("compiled", source) in observations


def test_registry_author_prompt_scopes_feature_goal_to_leaf(monkeypatch, tmp_path):
    """The registry file cannot be tasked with the whole combat/colony feature."""
    module, context, spec, _ = load_author(monkeypatch, tmp_path)
    spec['requirement'] = 'Fight aliens and colonize planets.'
    context['authoring_contract'] = {
        'canonical_leaf': 'minecraft/entity/registry',
        'responsibility': 'Implement only the registry responsibility of the supplied entity artifact.',
        'host_requirements': {'symbols': ['EntityType']},
    }
    from minecraft_mod_ai.construction_host_source import _build_host_java_prompt

    router = Router([])
    _, requirement, _, prompt, _ = _build_host_java_prompt(
        router, spec, context, package="demo", name="ModUnit", owner="demo.ModUnit",
        behaviors=(), source_context=(),
    )
    assert requirement == context['authoring_contract']['responsibility']
    assert prompt['requirement'] == context['authoring_contract']['responsibility']
    assert prompt['original_feature_goal'] == spec['requirement']
    assert prompt['construction_requirements']['canonical_leaf'] == 'minecraft/entity/registry'

def test_registry_without_verified_config_cannot_fall_back_to_model(monkeypatch, tmp_path):
    module, context, spec, _ = load_author(monkeypatch, tmp_path)
    context["authoring_contract"] = {"canonical_leaf": "minecraft/entity/registry"}
    router = Router([])
    with pytest.raises(ValueError, match="JAVA_HOST_REGISTRY_CONFIG_REQUIRED"):
        create(module, context, spec, router)
    assert router.calls == []


def test_legacy_route_flags_cannot_select_raw_author(monkeypatch):
    path = Path(__file__).resolve().parents[1] / "minecraft_mod_ai" / "construction_generation.py"
    code = path.read_text()
    assert "MMM_LEGACY_TYPED_IR" not in code
    assert "MMM_LEGACY_FILE_AUTHOR" not in code
    assert "compose_host_java_source(" in code
    assert "compose_complete_source(" not in code
    assert "compose_feature(" not in code


def test_historical_file_entrypoint_delegates_exact_contract(monkeypatch, tmp_path):
    module, context, spec, _ = load_author(monkeypatch, tmp_path)
    calls = []
    replacement = types.ModuleType("minecraft_mod_ai.construction_host_source")
    def typed(router, actual_spec, actual_context, **kwargs):
        calls.append((router, actual_spec, actual_context, kwargs))
        return GOOD
    replacement.compose_host_java_source = typed
    monkeypatch.setitem(sys.modules, replacement.__name__, replacement)
    router = Router([])
    behaviors = [{"behavior_id": "b", "intent": "register"}]
    sources = [{"path": "src/main/java/demo/Other.java"}]
    assert module.compose_complete_source(
        router, spec, context, package="demo", name="ModUnit", owner="demo.ModUnit",
        behaviors=behaviors, source_context=sources) == GOOD
    assert calls == [(router, spec, context, {"package": "demo", "name": "ModUnit",
        "owner": "demo.ModUnit", "behaviors": behaviors, "source_context": sources})]
    assert router.calls == []
    assert not (tmp_path / ".mmm" / "construction_files").exists()
