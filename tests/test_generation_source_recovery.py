"""Source dependencies keep their ordering and report terminal failures."""
from types import SimpleNamespace

import pytest

from minecraft_mod_ai import complete_orchestrator as production
from minecraft_mod_ai.complete_spec import ProductionModule
from minecraft_mod_ai.generation_source_recovery import SourceDependencyFailure
from minecraft_mod_ai.work_graph import DurableWorkLedger, WorkGraphPlan, WorkNode


@pytest.mark.parametrize("error", [
    SourceDependencyFailure("SOURCE_MEMBER_EFFECT_AUTHORING_STALLED", atomic_ref="producer[0]"),
    RuntimeError("LLAMA_DEGENERATE_REPEATED_OUTPUT"),
])
def test_generation_fails_once_and_retains_independent_results(tmp_path, monkeypatch, error):
    broken = ProductionModule("broken", "item", {})
    consumer = ProductionModule("consumer", "item", {}, depends_on=("broken",))
    peer = ProductionModule("peer", "item", {})
    modules = [broken, consumer, peer]
    nodes = tuple(
        WorkNode(module.module_id, "generate:content", module.module_id, module.depends_on,
                 {"kind": "module-shard", "generation_stage": "content",
                  "members": [production._module_dict(module)]})
        for module in modules
    )
    plan = WorkGraphPlan("test", "proposal", "graph", len(nodes), nodes)
    ledger = DurableWorkLedger(tmp_path / "ledger.sqlite3", proposal_hash="proposal", graph_hash="graph")
    ledger.sync_plan(plan)
    if isinstance(error, SourceDependencyFailure):
        error.job_id = "producer"
    calls = []

    def generate(*, modules, **kwargs):
        module, = modules
        calls.append(module.module_id)
        if module.module_id == "broken":
            raise error
        return {"status": "SUCCEEDED", "module_id": module.module_id}

    monkeypatch.setattr(production, "generate_extended_content", generate)
    monkeypatch.setattr(production, "compile_production_routing", lambda *_a, **_k: SimpleNamespace(
        route_by_module_id={module.module_id: SimpleNamespace(owner="native") for module in modules},
        contract_sha256=""))
    monkeypatch.setattr("minecraft_mod_ai.production_generation_preflight.validate_production_generation_project",
                        lambda *_a, **_k: None)
    platform = SimpleNamespace(minecraft_version=None, loader=None, yarn_mappings=None, host_facts_json=None)
    spec = SimpleNamespace(mod_id="test", package_name="example", platform=platform)
    approved = SimpleNamespace(base_proposal=SimpleNamespace(spec=spec), game_design={}, assets=())
    result = production.CompleteProductionOrchestrator(workspace_root=tmp_path)._execute_generation_work(
        approved=approved, ordered=modules, work_plan=plan, ledger=ledger,
        project_root=tmp_path, run_root=tmp_path,
        options=production.CompleteExecutionOptions(source_only=True), router=None)
    assert sorted(calls) == ["broken", "peer"]
    assert ledger.task("broken")["attempt"] == 1
    report = result["partial_failure_report"]
    assert report["failed_nodes"] == ["broken"]
    assert report["blocked_dependents"] == ["consumer"]
    assert report["independent_completed"] == ["peer"]
    if isinstance(error, SourceDependencyFailure):
        assert report["source_dependency_failures"]["broken"]["atomic_ref"] == "producer[0]"


def test_explicit_source_path_is_a_real_job_dependency(monkeypatch):
    import minecraft_mod_ai.generation_source_recovery as recovery
    import minecraft_mod_ai.task_template_catalog as catalog
    from minecraft_mod_ai.implementation_identity import ExecutorType
    path = "src/main/java/example/Producer.java"
    def job(job_id, spec, requires=(), produces=()):
        return SimpleNamespace(job_id=job_id, owner_module=job_id,
            executor_type=ExecutorType.PYTHON_GENERATOR, canonical_leaf="example",
            deterministic_inputs={"_canonical_inputs": spec},
            requires=requires, produces=produces)
    monkeypatch.setattr(catalog, "canonical_specification_input", lambda leaf, inputs: inputs)
    p = job("p", {"language": "java", "operation": "CREATE_FILE", "target_path": path})
    c = job("c", {"language": "java", "operation": "CREATE_FILE",
                  "target_path": "src/main/java/example/Consumer.java",
                  "bindings": {"required_content_source_paths_json": '["' + path + '"]'}})
    assert recovery.approved_source_job_edges([c, p]) == {"p": set(), "c": {"p"}}


def test_job_requiring_its_own_source_is_rejected_before_execution(monkeypatch):
    import minecraft_mod_ai.generation_source_recovery as recovery
    import minecraft_mod_ai.task_template_catalog as catalog
    from minecraft_mod_ai.implementation_identity import ExecutorType
    path = "src/main/java/example/Self.java"
    monkeypatch.setattr(catalog, "canonical_specification_input", lambda leaf, inputs: inputs)
    job = SimpleNamespace(job_id="self", owner_module="m",
        executor_type=ExecutorType.PYTHON_GENERATOR, canonical_leaf="example",
        deterministic_inputs={"_canonical_inputs": {"language": "java",
            "operation": "CREATE_FILE", "target_path": path,
            "bindings": {"required_content_source_paths_json": __import__("json").dumps([path])}}},
        requires=(), produces=())
    with pytest.raises(ValueError, match="SOURCE_RECOVERY_SELF_DEPENDENCY"):
        recovery.approved_source_job_edges([job])
