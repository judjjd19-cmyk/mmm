"""The production entrypoint uses operation authoring and accepted AST checkpoints."""
from __future__ import annotations

import json
from incremental_value_model import structured_values

from test_incremental_java_author import OperationCoder, _inputs, _compile_claims


def production_fixture(tmp_path, monkeypatch):
    import minecraft_mod_ai.construction_host_source as host
    behavior, spec, context, messages = _inputs()
    prompt = json.loads(messages[-1]["content"])
    prompt.update(inspected_target_api={}, materialized_prerequisite_api=[], host_state_work_order_scope={})
    events = prompt["available_fabric_callbacks"]
    context.update(project_root=str(tmp_path), java_classpath=["fixture"],
                   target={"loader": "fabric", "java_version": 25}, prerequisite_hashes={})
    context.pop("host_direct_feature_source")

    def forbidden(*args, **kwargs):
        raise AssertionError("New implementation must not enter capability/proof/whole-member planning")

    for target in ("feature_execution_route.select_feature_execution_route",
                   "feature_source_work_graph.build_source_work_graph",
                   "source_owned_site_choice.choose_verified_source_site",
                   "runtime_mutation_author.verify_native_runtime_mutation_coverage",
                   "feature_registration_proof.validate_registered_event_sources",
                   "first_pass_java_source.compose_first_pass_java"):
        monkeypatch.setattr("minecraft_mod_ai." + target, forbidden)
    monkeypatch.setattr(host, "_build_host_java_prompt", lambda *args, **kwargs: (
        {}, behavior["intent"], [behavior], prompt, []))
    monkeypatch.setattr("minecraft_mod_ai.host_fabric_callback_abi.callback_interfaces", lambda *args, **kwargs: events)
    def verify(source, **kwargs):
        try:
            _compile_claims(tmp_path, source, execute=False)
        except AssertionError as exc:
            raise RuntimeError(str(exc)) from exc
    monkeypatch.setattr("minecraft_mod_ai.construction_project_compile.verify_java_source_with_dependencies", verify)
    monkeypatch.setattr("minecraft_mod_ai.java_source_snapshot.record_compiled_sources", lambda *args, **kwargs: None)
    def build(coder):
        return host.compose_host_java_source(coder, spec, context, package="example", name="Feature",
                                            owner="example.Feature", behaviors=[behavior])
    return build


def test_production_uses_incremental_author_and_resumes_without_inference(tmp_path, monkeypatch):
    build = production_fixture(tmp_path, monkeypatch)
    coder = OperationCoder()
    source = build(coder)
    count = len(coder.requests) + len(coder.expression_requests)
    assert "mmmField1" in source
    assert build(coder) == source
    assert count == len(coder.requests) + len(coder.expression_requests)
    _compile_claims(tmp_path, source)


def test_an_empty_registrar_is_continued_with_new_code_instead_of_an_unmapped_failure(tmp_path, monkeypatch):
    build = production_fixture(tmp_path, monkeypatch)
    @structured_values
    class PrematureCoder(OperationCoder):
        premature = True

        def generate_structured_data(self, role, messages, *, data_name, parameters):
            task = json.loads(messages[-1]["content"])
            if self.premature and data_name.endswith("_kind"):
                self.premature = False
                return {"op": "complete"}
            if not self.requests:
                assert (
                    "CONSTRUCTION_FILE_BEHAVIOR_METHOD_MISSING" in task.get("javac_diagnostic", "")
                    or "COMPLETION_BEFORE_IMPLEMENTATION" in task.get("semantic_diagnostic", "")
                )
            return super().generate_structured_data(role, messages, data_name=data_name, parameters=parameters)
    _compile_claims(tmp_path, build(PrematureCoder()))
